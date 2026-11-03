"""One Simulink model per project (common/simulink) shared by every candidate, round and iteration.

Run with: python -m unittest discover -s tests -p test_common_simulink_model.py
"""
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Competition import competition_workspace as workspace
from Competition.candidate_network_config import save_candidate_network_config
from Optimize.agent_silhelper import sil_session
from Optimize.agent_silhelper.sil_session import close_shared_model, network_options
from Optimize.agent_optimize.agent_core.config import ProjectContext
from Optimize.agent_optimize.agent_core.tools.automation import AutomationTools, ModelLock

MODEL = 'MCS_STD_PMSM_MODEL.slx'


def contract(**overrides):
    return {**network_options(), 'schema_version': 1, 'protocol_version': 1,
            'role': 'server', 'connection_id': 'b' * 32,
            'simulink_to_controller_bytes': 264, 'controller_to_simulink_bytes': 200, **overrides}


def make_template(root: Path) -> Path:
    template = root / 'template'
    (template / 'src').mkdir(parents=True)
    (template / 'src/ctl_main.c').write_text('/* controller */', encoding='utf-8')
    simulate = template / 'project/simulate'
    simulate.mkdir(parents=True)
    (simulate / MODEL).write_bytes(b'template model')
    (simulate / 'scope_sources.json').write_text('{"ScopeData1": "Scope"}', encoding='utf-8')
    (simulate / 'load.csv').write_text('0,0\n', encoding='utf-8')
    (simulate / 'network.json').write_text(json.dumps(contract(receive_port=12700, transmit_port=12701)),
                                           encoding='utf-8')
    (simulate / 'GMP_Motor_Control_simulink.sln').write_text('', encoding='utf-8')
    return template


class WorkspaceIsolation:
    """Leave GMP, the hardware project and Visual Studio files out of these tests."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.template = make_template(self.root)
        self.gmp = self.root / 'gmp'
        for name in ('copy_f280049c_project', 'modify_simulink_vcxproj', 'modify_gmp_compiler_include_summaries'):
            patcher = patch.object(workspace, name, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(workspace, 'resolve_gmp_root', return_value=str(self.gmp))
        patcher.start()
        self.addCleanup(patcher.stop)

    def project(self, name='demo', **fields):
        project_root = self.root / name
        project_root.mkdir()
        project_json = project_root / f'{name}.json'
        project_json.write_text(json.dumps({'template_project_path': str(self.template),
                                            'gmp_path': str(self.gmp), 'max_iterations': 1, **fields}),
                                encoding='utf-8')
        return project_json

    def assert_candidate_uses(self, candidate_dir: Path, model: Path):
        candidate = json.loads((candidate_dir / 'candidate.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(candidate['simulink_model_path']), model)
        optimize = candidate_dir / 'log/optimize'
        automation = json.loads((optimize / 'agent_project.json').read_text(encoding='utf-8'))['automation']
        self.assertEqual(Path(automation['sim_model_path']), model)
        self.assertEqual(Path(automation['controller_network_json']),
                         (candidate_dir / 'project/simulate/network.json').resolve())
        bat = (optimize / 'run_local_quick.bat').read_text(encoding='utf-8')
        self.assertIn(f'set "MODEL_PATH={model}"', bat)
        self.assertIn(f'set "GMP_ROOT={self.gmp}"', bat)
        self.assertNotIn('--batch', bat)


class NewProjectTests(WorkspaceIsolation, unittest.TestCase):
    def test_new_project_puts_one_model_in_common(self):
        project_json = self.project()
        manifest = workspace.init_candidates(project_json, 2)
        common = (project_json.parent / 'common/simulink').resolve()
        model = common / MODEL
        self.assertEqual(Path(manifest['common_simulink_model']), model)
        self.assertEqual(model.read_bytes(), b'template model')
        self.assertEqual((common / 'load.csv').read_text(encoding='utf-8'), '0,0\n')
        self.assertTrue((common / 'scope_sources.json').is_file())
        network = json.loads((common / 'network.json').read_text(encoding='utf-8'))
        self.assertNotIn('connection_id', network)  # the model writes its own identity when prepared
        self.assertEqual((network['receive_port'], network['transmit_port']), (12700, 12701))
        for candidate in manifest['candidates']:
            self.assert_candidate_uses(Path(candidate['candidate_root']), model)
        # every later configuration (each round / resume) keeps the candidates on the common model
        for candidate in manifest['candidates']:
            workspace.configure_candidate_optimize(Path(candidate['candidate_json']))
            self.assert_candidate_uses(Path(candidate['candidate_root']), model)

    def test_existing_workspace_moves_to_the_common_model(self):
        project_json = self.project(shared_simulink_model=False)
        manifest = workspace.init_candidates(project_json, 2)
        self.assertIsNone(manifest['common_simulink_model'])
        first = Path(manifest['candidates'][0]['candidate_root'])
        self.assert_candidate_uses(first, (first / 'project/simulate' / MODEL).resolve())
        self.assertFalse((project_json.parent / 'common/simulink').exists())

        data = json.loads(project_json.read_text(encoding='utf-8'))
        data.pop('shared_simulink_model')
        project_json.write_text(json.dumps(data), encoding='utf-8')
        (project_json.parent / 'common/load.csv').write_text('1,2\n', encoding='utf-8')  # UI load curve
        for candidate in manifest['candidates']:
            workspace.configure_candidate_optimize(Path(candidate['candidate_json']))
        model = (project_json.parent / 'common/simulink' / MODEL).resolve()
        self.assertEqual((model.parent / 'load.csv').read_text(encoding='utf-8'), '1,2\n')
        for candidate in manifest['candidates']:
            self.assert_candidate_uses(Path(candidate['candidate_root']), model)

    def test_local_connection_settings_are_project_wide(self):
        project_json = self.project()
        manifest = workspace.init_candidates(project_json, 2)
        save_candidate_network_config(project_json, 'candidate_01', mode='local',
                                      receive_port=13000, transmit_port=13001)
        common = json.loads((project_json.parent / 'common/simulink/network.json').read_text(encoding='utf-8'))
        self.assertEqual((common['receive_port'], common['transmit_port']), (13000, 13001))
        second = Path(manifest['candidates'][1]['candidate_root']) / 'project/simulate/network.json'
        self.assertEqual(json.loads(second.read_text(encoding='utf-8'))['receive_port'], 13000)


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.model = root / 'common/simulink' / MODEL
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b'model')
        self.controller = root / 'candidate_01/project/simulate/network.json'
        self.controller.parent.mkdir(parents=True)
        self.root = root

    def tool(self, **automation):
        cfg = {'automation': {'sim_model_path': str(self.model), 'gmp_root': str(self.root),
                              'controller_network_json': str(self.controller), **automation}}
        return AutomationTools(ProjectContext(self.root, self.root / 'agent.json', self.root, cfg))

    def test_controller_receives_the_model_contract(self):
        tool = self.tool()
        job = 'Optimize.agent_optimize.agent_core.tools.automation.run_matlab_job'
        engine = 'Optimize.agent_optimize.agent_core.tools.automation.connect_shared_engine'
        with patch(job, return_value={'network_config': contract()}) as run, patch(engine, return_value=(None, 'batch')):
            self.assertTrue(tool.prepare_simulation().startswith('OK'))
            self.assertEqual(json.loads(self.controller.read_text())['connection_id'], 'b' * 32)
            # another candidate's process: the cached preparation still publishes to its controller
            self.controller.unlink()
            other = self.tool()
            self.assertIn('unchanged', other.prepare_simulation())
            self.assertEqual(run.call_count, 1)
            self.assertEqual(json.loads(self.controller.read_text())['connection_id'], 'b' * 32)

    def test_one_closed_loop_at_a_time(self):
        first, second = ModelLock(self.root / 'lock'), ModelLock(self.root / 'lock')
        first.acquire()
        waited, acquired = [], threading.Event()
        worker = threading.Thread(target=lambda: (second.acquire(on_wait=lambda: waited.append(1), poll_sec=0.05),
                                                  acquired.set()))
        worker.start()
        time.sleep(0.3)
        self.assertEqual(waited, [1])
        self.assertFalse(acquired.is_set())
        first.release()
        worker.join(5)
        self.assertTrue(acquired.is_set())
        second.release()

    def test_failed_start_releases_the_model(self):
        tool = self.tool(start_exe_bat_path='start.bat')
        with patch.object(tool, 'prepare_simulation', return_value='Error: bad model'), \
             patch.object(tool, 'build_solution', return_value='OK'):
            self.assertTrue(tool.run_closed_loop_once().startswith('Error:'))
        self.assertFalse(tool.model_lock.held)
        other = ModelLock(self.model.parent / '.motorai_sil.lock')
        other.acquire(on_wait=lambda: self.fail('model lock was not released'))
        other.release()


class CloseModelTests(unittest.TestCase):
    def test_close_only_with_a_shared_session(self):
        self.assertEqual(close_shared_model('model.slx', mode='batch'), 'no_shared_session')

        class Future:
            def result(self, timeout=None):
                return 'closed'

        class Engine:
            def __init__(self):
                self.calls = []

            def addpath(self, *args, **kwargs):
                self.calls.append('addpath')

            def motorai_sil_close(self, model, nargout=1, background=False):
                self.calls.append(('close', model, background))
                return Future()

        engine = Engine()
        with patch.object(sil_session, 'connect_shared_engine', return_value=(engine, 'MATLAB_1')), \
             patch.object(sil_session, 'release_orphaned_shared_runs', return_value=[]):
            self.assertEqual(close_shared_model('model.slx'), 'closed')
        self.assertEqual(engine.calls[0], 'addpath')
        self.assertTrue(engine.calls[1][2])


if __name__ == '__main__':
    unittest.main()
