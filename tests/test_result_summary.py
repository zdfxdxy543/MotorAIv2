"""调优结果面板：本地生成的中文结果摘要与 Agent 分析译文缓存（不需要 Qt、不调用大模型）。"""
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate/ui'))
sys.path.insert(0, str(ROOT / 'tests'))

from core import result_summary as rs  # noqa: E402
from test_result_charts_archive import add_iteration, evaluation, write_json  # noqa: E402

COLORS = {'text': '#111111', 'muted': '#666666', 'good': '#00aa00', 'bad': '#cc0000'}
CONDITIONS = {'overall_score_min': 85, 'metric_error_count_max': 0, 'metric_score_min': 80}


def full_evaluation(score, settle_score):
    data = evaluation(score, settle=0.565, settle_score=settle_score)
    scores = [m['score'] for m in data['metrics'].values()]
    data.update(metric_error_count=0, metric_ok_count=3, min_metric_score=min(scores))
    return data


class ResultSummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'proj'
        self.pj = self.root / 'proj.json'
        write_json(self.pj, {'stop_conditions': CONDITIONS})
        r1 = self.root / 'rounds/round_01/candidates'
        add_iteration(r1 / 'candidate_01', 1, score=70.0, params={'VEL_KP': 1.0},
                      evaluation_data=full_evaluation(70.0, 50.0))
        add_iteration(r1 / 'candidate_02', 1, score=86.0, params={'VEL_KP': 2.0},
                      evaluation_data=full_evaluation(86.0, 69.6))
        write_json(self.root / 'rounds/round_01/round_feedback.json', {'winner': {'candidate_id': 'candidate_02'}})
        r2 = self.root / 'rounds/round_02/candidates/candidate_01'
        add_iteration(r2, 1, score=80.0, params={'VEL_KP': 3.0}, evaluation_data=full_evaluation(80.0, 60.0))
        add_iteration(r2, 2, score=86.0, params={'VEL_KP': 4.0}, evaluation_data=full_evaluation(86.0, 69.6))
        write_json(self.root / 'rounds/round_02/round_feedback.json', {'winner': {'candidate_id': 'candidate_01'}})
        write_json(r2 / 'tuning_result.json', {'rounds': [{'assistant_summary': 'older'},
                                                          {'assistant_summary': '  Iteration 2 complete.  '}]})

    def tearDown(self):
        self.tmp.cleanup()

    def test_global_best_ties_keep_earliest_round(self):
        best, rounds = rs.find_global_best(self.root)
        self.assertEqual(rounds, [1, 2])
        self.assertEqual((best.round_number, best.candidate.candidate_id, best.iteration.index), (1, 'candidate_02', 1))

    def test_summary_conditions_metrics_location_parameters(self):
        s = rs.build_summary(self.root, self.pj)
        self.assertEqual(s.score, 86.0)
        self.assertFalse(s.all_met)
        self.assertEqual([(c.label, c.ok) for c in s.checks],
                         [('总分 ≥ 85', True), ('评价报错项 ≤ 0', True), ('单项最低分 ≥ 80', False)])
        self.assertEqual(s.checks[2].actual, '69.6（转速调整时间）')
        failed = s.failed_metrics
        self.assertEqual([m.label for m in failed], ['转速调整时间', '转速稳态误差'])
        self.assertEqual(failed[0].gap, '超出 0.065 s')
        self.assertEqual(failed[1].gap, '')  # 1.5 rad/s 未超出要求，但 79.97 分 < 80
        self.assertEqual(s.location_text, '第 1 轮 · candidate_02 · 第 1 次迭代（该方案本轮共 1 次）')
        self.assertEqual(s.parameters, [('VEL_KP', 2.0)])
        self.assertIsNone(s.unfinished_round)
        page = rs.summary_html(s, COLORS)
        for needle in ('总分 86', '未满足全部停止条件', '未达标：转速调整时间、转速稳态误差', '79.9 分',
                       '最佳出现在', '共 2 轮', 'VEL_KP'):
            self.assertIn(needle, page)
        self.assertNotIn('尚未结束', page)

    def test_unfinished_round_and_all_met(self):
        (self.root / 'rounds/round_02/round_feedback.json').unlink()
        r2 = self.root / 'rounds/round_02/candidates/candidate_01'
        data = full_evaluation(95.0, 90.0)
        data['metrics']['speed_steady_state_error']['score'] = 88.0
        data['min_metric_score'] = 88.0
        add_iteration(r2, 3, score=95.0, params={'VEL_KP': 5.0}, evaluation_data=data)
        s = rs.build_summary(self.root, self.pj)
        self.assertTrue(s.all_met)
        self.assertEqual(s.unfinished_round, 2)
        self.assertEqual(s.location_text, '第 2 轮 · candidate_01 · 第 3 次迭代（该方案本轮共 3 次）')
        page = rs.summary_html(s, COLORS)
        self.assertIn('已满足全部停止条件', page)
        self.assertIn('各单项均已达标', page)
        self.assertIn('第 2 轮尚未结束', page)
        self.assertEqual(rs.agent_analysis_from_payload(
            json.loads(rs.best_tuning_result_path(s.best).read_text(encoding='utf-8'))), 'Iteration 2 complete.')

    def test_no_conditions_means_not_met(self):
        checks, met = rs.stop_condition_checks({'overall_score': 99}, {})
        self.assertEqual((checks, met), ([], False))
        write_json(self.pj, {})
        s = rs.build_summary(self.root, self.pj)
        self.assertIsNone(s.all_met)
        self.assertIn('项目未设置停止条件', rs.summary_html(s, COLORS))

    def test_summary_from_evaluation_without_archive(self):
        s = rs.build_summary_from_evaluation(full_evaluation(90.0, 85.0), self.pj)
        self.assertIsNone(s.best)
        self.assertEqual(s.location_text, '')
        self.assertNotIn('最佳出现在', rs.summary_html(s, COLORS))

    def test_translation_cache_roundtrip(self):
        self.assertIsNone(rs.cached_translation(self.root, 'Iteration 2 complete.'))
        rs.save_translation(self.root, 'Iteration 2 complete.', ' 第 2 次迭代完成。 ', 'deepseek-flash')
        rs.save_translation(self.root, 'other text', '其他', 'm2')
        hit = rs.cached_translation(self.root, 'Iteration 2 complete.')
        self.assertEqual((hit['text'], hit['model']), ('第 2 次迭代完成。', 'deepseek-flash'))
        self.assertIsNone(rs.cached_translation(self.root, 'Iteration 2 complete!'))
        self.assertTrue((self.root / 'log/ui/agent_analysis_zh.json').is_file())


if __name__ == '__main__':
    unittest.main()
