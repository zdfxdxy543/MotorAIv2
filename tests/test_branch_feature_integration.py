"""Developping features integrated with main's hardware and cancellable tasks."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate/ui'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt5.QtWidgets import QApplication
from panels.main_program import MainProgramPanel, IntentConfirmCard
from panels.requirement import RequirementPanel
from panels.tuning_result import TuningResultPanel
from widgets.chat import ChatStreamWidget
from workflow.agent_flow import ACTION_START_TUNING
from Optimize.agent_optimize.agent_core.app import _append_final_history_record
from Optimize.agent_optimize.agent_core.config import ProjectContext
from Optimize.agent_optimize.agent_core.parameters.parameter_history import (
    append_optimization_history, read_optimization_history,
)
from Optimize.agent_optimize.agent_core.tools.optimization import OptimizationTools
from Competition import competition_runner
from Competition.f280049c_project import TEMPLATE, copy_f280049c_project
from ui_main import MainWindow
from PyQt5.QtCore import QProcess


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


class FeatureIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def panel(self, cls, getter):
        panel = cls(project_json_getter=getter)
        self.addCleanup(panel.deleteLater)
        return panel

    def test_history_compares_with_best_after_rollback_and_updates_best(self):
        path = self.root / 'history.jsonl'
        for score in (90, 60, 70, 95):
            append_optimization_history(path, {'overall_score': score})
        records = read_optimization_history(path, limit=0)
        self.assertFalse(records[2]['overall_score_improved'])
        self.assertEqual(records[2]['previous_overall_score'], 60)
        self.assertEqual(records[2]['overall_score_delta'], 10)
        self.assertEqual(records[2]['best_score_so_far'], 90)
        self.assertTrue(records[3]['overall_score_improved'])
        self.assertEqual(records[3]['best_score_so_far'], 95)

    def test_round_archive_keeps_standalone_hardware_with_its_own_sources(self):
        gmp = Path(os.environ.get('GMP_PRO_LOCATION') or ROOT.parents[1] / 'gmp_pro')
        if not (gmp / 'gmp_core.h').exists():
            self.skipTest('needs local gmp_pro for the linked CCS library sources')
        project = self.root / 'project.json'
        write_json(project, {'gmp_path': str(gmp), 'max_rounds': 2})
        candidate = self.root / 'candidates/candidate_01'
        shutil.copytree(TEMPLATE / 'src', candidate / 'src')
        hardware = copy_f280049c_project(candidate, gmp_root=gmp)
        write_json(self.root / 'rounds/round_02/candidate_profiles.json', {'profiles': []})
        log = candidate / 'log/optimize'
        write_json(log / 'evaluation_result.json', {'overall_score': 95})
        (log / 'optimization_history.jsonl').write_text('{"overall_score":95}\n')
        with patch.object(competition_runner, 'ensure_candidates', return_value=[candidate]), \
                patch.object(competition_runner, 'configure_optimize', return_value=[]), \
                patch.object(competition_runner, 'generate_candidates', return_value={'results': []}), \
                patch.object(competition_runner, 'read_score', return_value={}):
            competition_runner.run_competition(project, candidates=1, parallel=1,
                optimize_parallel=1, dry_run=False, skip_generate=False, skip_optimize=True,
                force_init=False, round_number=2)
        archive = self.root / 'rounds/round_01/candidates/candidate_01'
        self.assertEqual((archive / 'src/ctl_main.c').read_bytes(), (candidate / 'src/ctl_main.c').read_bytes())
        archived_hw = archive / 'project/f280049c'
        self.assertEqual((archived_hw / 'xplt/ctrl_settings.h').read_bytes(),
                         (hardware / 'xplt/ctrl_settings.h').read_bytes())
        self.assertNotEqual((archived_hw / '.project').read_bytes(), (hardware / '.project').read_bytes())
        self.assertTrue((archived_hw / '../../src/ctl_main.c').resolve().is_relative_to(archive))
        self.assertEqual(json.loads((archive / 'log/optimize/evaluation_result.json').read_text())['overall_score'], 95)
        self.assertFalse((log / 'optimization_history.jsonl').exists())
        self.assertFalse((log / 'evaluation_result.json').exists())

    def test_final_history_uses_evaluated_parameters_before_rollback(self):
        header = self.root / 'paras.generated.h'
        header.write_text('// Start Paras Define\n#define VEL_KP 8.0f\n// End Paras Define\n')
        evaluation = self.root / 'evaluation.json'
        history = self.root / 'history.jsonl'
        write_json(evaluation, {'overall_score': 70})
        ctx = ProjectContext(self.root, self.root / 'agent.json', self.root, {'automation': {
            'parameter_header': str(header), 'evaluation_result': str(evaluation),
            'optimization_history': str(history),
        }})
        tool = OptimizationTools(ctx)
        tool._best_score = 90
        tool._best_parameters = {'VEL_KP': 4.0}
        with patch.object(tool.automation_tools, 'run_closed_loop_once', return_value='OK: simulated'), \
                patch.object(tool.evaluation_tools, 'evaluate_simulation_result', return_value='OK: evaluated'):
            context = json.loads(tool.run_one_tuning_iteration(header_path=str(header)))
        self.assertTrue(context['parameters_rolled_back'])
        _append_final_history_record(ctx, self.root / 'job.json', {}, header)
        _append_final_history_record(ctx, self.root / 'job.json', {}, header)
        records = read_optimization_history(history, limit=0)
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0]['is_final'])
        self.assertEqual(records[0]['parameters_before']['VEL_KP'], 8)
        self.assertEqual(records[0]['parameters_after']['VEL_KP'], 4)
        self.assertEqual(records[0]['overall_score'], 70)
        with patch.object(tool.automation_tools, 'run_closed_loop_once', return_value='Error: build failed'):
            tool.run_one_tuning_iteration(header_path=str(header))
        self.assertNotIn('_last_tuning_evaluation', ctx.automation())

    def test_historical_best_report_and_open_button_resolve_same_candidate(self):
        project = self.root / 'project.json'
        write_json(project, {})
        panel = self.panel(TuningResultPanel, lambda: project)
        current = self.root / 'candidates/candidate_01/log/optimize/tuning_result.json'
        historical = self.root / 'rounds/round_01/candidates/candidate_02/log/optimize/tuning_result.json'
        write_json(current, {'final_evaluation': {'overall_score': 80}})
        write_json(historical, {'final_evaluation': {'overall_score': 95}})
        payload = {'winner': {'candidate_id': 'candidate_01', 'tuning_result': str(current)},
                   'scoreboard': [{'candidate_id': 'candidate_01', 'overall_score': 80,
                                   'tuning_result': str(current)}]}
        write_json(self.root / 'competition_run_result.json', payload)
        write_json(self.root / 'rounds/iteration_summary.json', {'overview': {
            'best_score_candidate': 'candidate_02', 'best_score_round': 1, 'best_score_overall': 95,
        }})
        self.assertEqual(panel._candidate_result_from_competition(payload), historical)
        self.assertEqual(panel._competition_details(payload)['winner_id'], 'candidate_02')
        with patch('panels.tuning_result.os.startfile') as start:
            panel._open_best_candidate_folder()
        start.assert_called_once_with(str(historical.parents[2]))
        # An unscored current result must not hide a scored historical winner.
        payload['scoreboard'][0]['overall_score'] = None
        self.assertEqual(panel._candidate_result_from_competition(payload), historical)
        panel._clear_watch_paths()

    def test_background_reply_goes_to_original_project_record(self):
        first, second = self.root / 'a/project.json', self.root / 'b/project.json'
        write_json(first, {})
        write_json(second, {})
        panel = self.panel(MainProgramPanel, lambda: second)
        before = list(panel.chat_history)
        panel.append_chat_for_project('assistant', 'finished A', first)
        self.assertEqual(panel.chat_history, before)
        record = json.loads((first.parent / 'record.json').read_text(encoding='utf-8'))
        self.assertEqual(record['main_program'][-1]['text'], 'finished A')

    def test_background_competition_completion_keeps_last_round_and_original_record(self):
        first, second = self.root / 'a/project.json', self.root / 'b/project.json'
        write_json(first, {'max_rounds': 2})
        write_json(second, {})
        write_json(first.parent / 'rounds/round_02/round_feedback.json', {
            'winner': {'candidate_id': 'candidate_01', 'overall_score': 95},
            'requirement_satisfied': True,
        })
        panel = self.panel(MainProgramPanel, lambda: second)
        panel.set_tuning_active(True)
        before = list(panel.chat_history)
        process = Mock(_motorai_round=1, _motorai_project=first,
                       _motorai_stop_requested=False, _motorai_progress_buffer=b'',
                       _motorai_stdout_path=first.parent / 'stdout.txt')
        process.readAllStandardOutput.return_value = '[progress] 第 2 轮开始，共 2 个候选方案。\n'.encode()
        window = SimpleNamespace(_competition_process=process, _tuning_task_panel=panel,
            get_current_project_json_path=lambda: second,
            right_panel=lambda: SimpleNamespace(main_program_panel=panel),
            result_charts_panel=Mock(), tuning_result_panel=Mock())
        window._read_competition_progress = lambda proc, path: MainWindow._read_competition_progress(window, proc, path)
        MainWindow._on_competition_finished(window, 0, QProcess.NormalExit, first, process)
        self.assertIsNone(window._competition_process)
        self.assertFalse(panel._tuning_active)
        self.assertEqual(panel.send_btn.text(), '发送')
        self.assertEqual(panel.chat_history, before)
        record = json.loads((first.parent / 'record.json').read_text(encoding='utf-8'))
        self.assertIn('第 2 轮调优已完成', record['main_program'][-1]['text'])
        self.assertIn('95', record['main_program'][-1]['text'])
        window.result_charts_panel.reload_for_project.assert_not_called()
        window.tuning_result_panel.refresh_from_project.assert_not_called()

    def test_background_competition_launch_error_clears_stop_button(self):
        first, second = self.root / 'a/project.json', self.root / 'b/project.json'
        write_json(first, {})
        write_json(second, {})
        panel = self.panel(MainProgramPanel, lambda: second)
        panel.set_tuning_active(True)
        before = list(panel.chat_history)
        process = Mock(_motorai_project=first)
        process.errorString.return_value = 'test launch failure'
        window = SimpleNamespace(_competition_process=process,
            get_current_project_json_path=lambda: second,
            right_panel=lambda: SimpleNamespace(main_program_panel=panel))
        MainWindow._on_competition_error(window, process, QProcess.FailedToStart)
        self.assertIsNone(window._competition_process)
        self.assertFalse(panel._tuning_active)
        self.assertEqual(panel.send_btn.text(), '发送')
        self.assertEqual(panel.chat_history, before)
        record = json.loads((first.parent / 'record.json').read_text(encoding='utf-8'))
        self.assertIn('test launch failure', record['main_program'][-1]['text'])

    def test_metrics_worker_keeps_project_after_switch_and_does_not_update_other_table(self):
        first, second = self.root / 'a/project.json', self.root / 'b/project.json'
        write_json(first, {})
        write_json(second, {})
        current = [first]
        panel = self.panel(RequirementPanel, lambda: current[0])
        entered, release = threading.Event(), threading.Event()
        observed = []
        def generate():
            entered.set()
            release.wait(3)
            observed.append(panel._project_json_path())
            panel._update_param_table({'speed': {'target_value': 123}})
        with ExitStack() as stack:
            stack.enter_context(patch.object(panel, '_generate_task_type', side_effect=generate))
            for name in ('_generate_signals_targets_events', '_generate_metrics',
                         '_generate_targets_from_metrics', '_generate_stop_conditions'):
                stack.enter_context(patch.object(panel, name))
            completion = Mock()
            panel.set_completion_callback(completion)
            panel.on_chat_success('requirements A')
            self.assertTrue(entered.wait(2))
            current[0] = second
            release.set()
            self.assertTrue(panel.chat_worker.wait(3000))
            self.app.processEvents()
            self.assertEqual(observed, [first.resolve()])
            self.assertEqual(panel.param_table.rowCount(), 0)
            self.assertEqual(json.loads(second.read_text()), {})
            completion.assert_not_called()

    def test_intent_confirmation_survives_reload_without_reexecuting(self):
        project = self.root / 'project.json'
        write_json(project, {})
        panel = self.panel(MainProgramPanel, lambda: project)
        panel._append_intent_confirm_card('start tuning', {'action': ACTION_START_TUNING})
        item = panel.chat_history[-1]
        with patch.object(panel, '_execute_confirmed_route') as execute:
            panel._resolve_intent_confirmation(item, 'confirmed', 'start tuning', ACTION_START_TUNING)
            execute.assert_called_once()
            panel._load_chat_record()
            execute.assert_called_once()
        cards = panel.chat_view.findChildren(IntentConfirmCard)
        self.assertTrue(cards)
        self.assertFalse(cards[-1].confirm_btn.isEnabled())
        self.assertEqual(panel.chat_history[-1]['status'], 'confirmed')

    def test_user_message_finishes_typing_queue_and_reload_stops_timers(self):
        stream = ChatStreamWidget()
        self.addCleanup(stream.deleteLater)
        stream.append_message('assistant', 'first answer', animate=True)
        stream.append_message('assistant', 'second answer', animate=True)
        stream.append_message('user', 'next question')
        bubbles = [row[2] for row in stream.message_rows[:2]]
        self.assertEqual([b.raw_text for b in bubbles], ['first answer', 'second answer'])
        self.assertFalse(any(b.is_typing() for b in bubbles))
        stream.append_message('assistant', 'pending answer', animate=True)
        pending = stream._typing_bubble
        stream.clear_messages()
        self.assertFalse(pending._typing_timer.isActive())
        self.assertIsNone(stream._typing_bubble)


if __name__ == '__main__':
    unittest.main()
