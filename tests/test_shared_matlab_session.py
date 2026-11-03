"""Shared MATLAB session for local SIL jobs.

Run with: python -m unittest discover -s tests -p test_shared_matlab_session.py
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Optimize.agent_silhelper import sil_session
from Optimize.agent_silhelper.sil_session import (connect_shared_engine, network_options,
                                                   release_orphaned_shared_runs, run_matlab_job,
                                                   sil_matlab_mode)


def contract():
    return {**network_options(), 'schema_version': 1, 'protocol_version': 1,
            'role': 'server', 'connection_id': 'a' * 32,
            'simulink_to_controller_bytes': 264, 'controller_to_simulink_bytes': 200}


def dead_pid():
    process = subprocess.Popen([sys.executable, '-c', 'pass'])
    process.wait()
    return process.pid


class FakeFuture:
    def __init__(self, finish, hang=False):
        self.finish, self.hang, self.cancelled = finish, hang, False

    def result(self, timeout=None):
        if self.hang:
            raise TimeoutError()
        self.finish()

    def cancel(self):
        self.cancelled = True
        return True


class FakeEngine:
    """Stands in for matlab.engine: the job writes result.json like motorai_sil_job.m does."""

    def __init__(self, marker_directory, hang=False):
        self.marker_directory, self.hang, self.markers_during_job, self.future = marker_directory, hang, [], None

    def addpath(self, *args, **kwargs):
        pass

    def motorai_sil_job(self, request_path, nargout=0, stdout=None, stderr=None, background=False):
        assert background
        self.markers_during_job = [json.loads(path.read_text(encoding='utf-8'))
                                   for path in self.marker_directory.glob('*.json')]
        request = json.loads(Path(request_path).read_text(encoding='utf-8'))

        def finish():
            Path(request['result_path']).write_text(json.dumps(
                {'status': 'done' if request['action'] == 'run' else 'prepared',
                 'diagnostics': {}, 'raw_scopes': {}, 'network_config': contract()}), encoding='utf-8')
        self.future = FakeFuture(finish, self.hang)
        return self.future


class SharedSessionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.markers = root / 'markers'
        self.gmp = root / 'gmp'
        (self.gmp / 'tools/gmp_sil/sil_helper').mkdir(parents=True)
        (self.gmp / 'tools/gmp_sil/sil_helper/gmp_sil_helper.hpp').write_text('', encoding='utf-8')
        self.model = root / 'model.slx'
        self.model.write_bytes(b'model')
        patcher = patch.object(sil_session, '_marker_directory', return_value=self.markers)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temporary.cleanup)
        self.receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.receiver.bind(('127.0.0.1', 0))
        self.receiver.settimeout(2)
        self.addCleanup(self.receiver.close)
        self.port = self.receiver.getsockname()[1]

    def network(self):
        return {'transport': 'udp', 'receive_port': 1 if self.port != 1 else 2, 'transmit_port': self.port}

    def test_mode_selection(self):
        with patch.dict(os.environ, {sil_session.SIL_MATLAB_MODE_ENV: 'batch'}):
            self.assertEqual(sil_matlab_mode(), 'batch')
            self.assertEqual(connect_shared_engine(), (None, 'batch'))
        self.assertEqual(sil_matlab_mode('SHARED'), 'shared')
        with self.assertRaises(ValueError):
            sil_matlab_mode('fast')

    def test_shared_run_marks_and_unmarks_the_session(self):
        engine = FakeEngine(self.markers)
        result = run_matlab_job(self.model, action='run', gmp_root=self.gmp, network=self.network(),
                                engine=engine)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(len(engine.markers_during_job), 1)
        marker = engine.markers_during_job[0]
        self.assertEqual((marker['pid'], marker['simulink_port']), (os.getpid(), self.port))
        self.assertEqual(list(self.markers.glob('*.json')), [])
        # preparation never talks to a controller and leaves no marker
        run_matlab_job(self.model, gmp_root=self.gmp, network=self.network(), engine=FakeEngine(self.markers))
        self.assertEqual(list(self.markers.glob('*.json')), [])

    def test_shared_run_timeout_aborts_the_simulation(self):
        engine = FakeEngine(self.markers, hang=True)
        with self.assertRaises(TimeoutError):
            run_matlab_job(self.model, action='run', gmp_root=self.gmp, network=self.network(),
                           engine=engine, timeout_sec=1)
        data, _ = self.receiver.recvfrom(64)
        self.assertLess(len(data), 16)  # shorter than any GMP SIL frame header
        self.assertTrue(engine.future.cancelled)
        self.assertEqual(list(self.markers.glob('*.json')), [])

    def test_release_only_aborts_runs_whose_owner_has_gone(self):
        self.markers.mkdir()
        (self.markers / 'alive.json').write_text(json.dumps(
            {'pid': os.getpid(), 'model': 'alive', 'transport': 'udp', 'simulink_port': self.port}), encoding='utf-8')
        (self.markers / 'dead.json').write_text(json.dumps(
            {'pid': dead_pid(), 'model': 'dead', 'transport': 'udp', 'simulink_port': self.port}), encoding='utf-8')
        (self.markers / 'broken.json').write_text('{', encoding='utf-8')
        self.assertEqual(sorted(release_orphaned_shared_runs()), ['broken', 'dead'])
        self.receiver.recvfrom(64)
        self.assertEqual([path.name for path in self.markers.glob('*.json')], ['alive.json'])

    def test_simulation_bats_do_not_force_a_separate_matlab(self):
        bat = (ROOT / 'Optimize/agent_silhelper/run_local_quick.bat').read_text(encoding='utf-8')
        workspace = (ROOT / 'Competition/competition_workspace.py').read_text(encoding='utf-8')
        self.assertNotIn('run_local_job.py" --batch', bat)
        self.assertNotIn('run_local_job}" --batch', workspace)


if __name__ == '__main__':
    unittest.main()
