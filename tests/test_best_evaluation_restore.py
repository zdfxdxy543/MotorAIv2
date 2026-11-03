"""A job whose last simulation scored below its best reports the best one (no re-simulation)."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from Optimize.agent_optimize.agent_core.app import (  # noqa: E402
    _append_final_history_record,
    _restore_best_evaluation,
)
from Optimize.agent_optimize.agent_core.config import ProjectContext  # noqa: E402
from Optimize.agent_optimize.agent_core.parameters.parameter_header_editor import (  # noqa: E402
    read_tunable_parameters,
)
from Optimize.agent_optimize.agent_core.parameters.parameter_history import (  # noqa: E402
    read_optimization_history,
)
from Optimize.agent_optimize.agent_core.tools.optimization import OptimizationTools  # noqa: E402


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding='utf-8')


def evaluation(score: float, run: str) -> dict:
    return {'status': 'ok', 'overall_score': score, 'min_metric_score': score, 'run': run,
            'metrics': {}, 'scoring_summary': {'overall_score': score}}


class BestEvaluationRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.header = self.root / 'src/paras.generated.h'
        self.header.parent.mkdir(parents=True)
        self.header.write_text('// Start Paras Define\n#define TARGET_WC 8.0f\n// End Paras Define\n')
        self.log = self.root / 'log/optimize'
        self.evaluation = self.log / 'evaluation_result.json'
        self.summary = self.log / 'evaluation_summary.txt'
        self.history = self.log / 'optimization_history.jsonl'
        self.processed = self.log / 'simulation/processed.json'
        self.ctx = ProjectContext(self.log, self.log / 'agent_project.json', self.log, {'automation': {
            'parameter_header': str(self.header), 'evaluation_result': str(self.evaluation),
            'evaluation_summary': str(self.summary), 'optimization_history': str(self.history),
            'simulation_result': str(self.processed),
        }})
        self.tool = OptimizationTools(self.ctx)

    def run_once(self, score: float, run: str) -> dict:
        def simulate():
            write_json(self.processed, {'run': run})
            return 'OK: simulated'

        def evaluate(**_kwargs):
            write_json(self.evaluation, evaluation(score, run))
            return 'OK: evaluated'

        with patch.object(self.tool.automation_tools, 'run_closed_loop_once', side_effect=simulate), \
                patch.object(self.tool.evaluation_tools, 'evaluate_simulation_result', side_effect=evaluate):
            return json.loads(self.tool.run_one_tuning_iteration(header_path=str(self.header)))

    def apply(self, value: float) -> None:
        text = self.tool.apply_parameter_update_and_record(
            updates={'TARGET_WC': value}, agent_reason='test', header_path=str(self.header), backup=False)
        self.assertNotIn('Error', text[:20], text)

    def test_degraded_last_run_reports_best_score_and_waveform(self):
        self.run_once(70, 'run1')
        self.apply(14.0)
        self.run_once(82, 'run2')
        self.apply(24.0)
        context = self.run_once(0, 'run3')  # last iteration: simulate only
        self.assertTrue(context['parameters_rolled_back'])
        _append_final_history_record(self.ctx, self.root / 'job.json', {}, self.header)

        records = read_optimization_history(self.history, limit=0)
        self.assertEqual(len(records), 3)
        best = records[1]
        self.assertEqual(best['parameters_evaluated']['TARGET_WC'], 14.0)
        self.assertEqual(json.loads((self.log / best['processed_snapshot']).read_text())['run'], 'run2')
        self.assertEqual(records[2]['parameters_evaluated']['TARGET_WC'], 24.0)
        self.assertTrue(records[2]['is_final'])

        info = _restore_best_evaluation(self.ctx, self.header)
        self.assertEqual(info['overall_score'], 82)
        self.assertEqual(info['last_overall_score'], 0)
        self.assertTrue(info['waveform_restored'])
        self.assertNotIn('header_repatched', info)
        self.assertEqual(json.loads(self.evaluation.read_text())['run'], 'run2')
        self.assertEqual(json.loads(self.processed.read_text())['run'], 'run2')
        self.assertIn('82', self.summary.read_text(encoding='utf-8'))
        self.assertEqual(read_tunable_parameters(self.header)['TARGET_WC'], 14.0)
        # The rejected trial stays in the history untouched.
        self.assertEqual(len(read_optimization_history(self.history, limit=0)), 3)
        # Raw data is not copied per iteration.
        self.assertEqual(sorted(p.name for p in (self.processed.parent / 'iterations').iterdir()),
                         ['001_processed.json', '002_processed.json', '003_processed.json'])

    def test_best_last_run_is_left_alone(self):
        self.run_once(70, 'run1')
        self.apply(14.0)
        self.run_once(82, 'run2')
        _append_final_history_record(self.ctx, self.root / 'job.json', {}, self.header)
        self.assertIsNone(_restore_best_evaluation(self.ctx, self.header))
        self.assertEqual(json.loads(self.processed.read_text())['run'], 'run2')

    def test_history_without_snapshots_restores_score_only_and_fixes_header(self):
        # Records written before this change: no parameters_evaluated / processed_snapshot.
        self.history.parent.mkdir(parents=True, exist_ok=True)
        with self.history.open('w', encoding='utf-8') as handle:
            for wc, score in ((8.0, 70), (14.0, 82)):
                handle.write(json.dumps({'parameters_before': {'TARGET_WC': wc},
                                         'evaluation_result': evaluation(score, f'wc{wc}'),
                                         'overall_score': score}) + '\n')
        write_json(self.evaluation, evaluation(0, 'last'))
        write_json(self.processed, {'run': 'last'})
        self.header.write_text('// Start Paras Define\n#define TARGET_WC 24.0f\n// End Paras Define\n')
        info = _restore_best_evaluation(self.ctx, self.header)
        self.assertFalse(info['waveform_restored'])
        self.assertEqual(info['header_repatched'], ['TARGET_WC'])
        self.assertEqual(json.loads(self.evaluation.read_text())['overall_score'], 82)
        self.assertEqual(json.loads(self.processed.read_text())['run'], 'last')
        self.assertEqual(read_tunable_parameters(self.header)['TARGET_WC'], 14.0)


if __name__ == '__main__':
    unittest.main()
