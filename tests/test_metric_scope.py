"""Metric-scope filter: only quantities named in the requirement are scored (no Qt needed)."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate/ui'))
from core.metric_scope import (  # noqa: E402
    append_metric_analysis_log,
    filter_metric_items,
    mentioned_physical_quantities,
)

ALL_COMBOS = [
    {'combo': f'{quantity}_{metric}', 'constraints': []}
    for quantity in ('speed', 'torque', 'iq', 'id')
    for metric in ('overshoot', 'settling_time', 'steady_state_error')
]


def combos(items):
    return [item['combo'] for item in items]


class MentionedQuantityTests(unittest.TestCase):
    def test_loop_structure_is_not_a_scored_quantity(self):
        for text in (
            '针对 current_loop 与 mech_loop 控制器结构，在目标转速为 1000 rpm 的工况下，要求调整时间不超过 0.5 s',
            '在电流环与机械环控制器结构下，转速目标值为1000rpm，超调量不超过3%',
            '在现有电流内环与速度外环结构不变的前提下，转速1000rpm',
        ):
            self.assertEqual(mentioned_physical_quantities(text), {'speed'}, text)

    def test_named_quantities(self):
        self.assertEqual(mentioned_physical_quantities('转矩响应时间小于20ms，转速1000rpm'), {'speed', 'torque'})
        self.assertEqual(mentioned_physical_quantities('iq 超调<5%'), {'iq'})
        self.assertEqual(mentioned_physical_quantities('d轴电流稳态误差小于0.1A'), {'id'})
        self.assertEqual(mentioned_physical_quantities('电流超调不超过10%'), {'iq', 'id'})
        self.assertEqual(mentioned_physical_quantities('candidate_id 与 grid 无关'), set())

    def test_union_over_texts(self):
        self.assertEqual(mentioned_physical_quantities('转速1000rpm', 'q轴电流超调<5%'), {'speed', 'iq'})


class FilterTests(unittest.TestCase):
    def test_speed_requirement_keeps_only_speed(self):
        result = filter_metric_items(ALL_COMBOS, '转速目标1000rpm，调整时间0.5s以内，超调量3%以内，稳态误差3%以内')
        self.assertEqual(combos(result['items']),
                         ['speed_overshoot', 'speed_settling_time', 'speed_steady_state_error'])
        self.assertEqual(len(result['dropped']), 9)

    def test_two_requested_metrics_stay_two(self):
        items = [{'combo': 'speed_overshoot'}, {'combo': 'speed_settling_time'}, {'combo': 'iq_overshoot'}]
        result = filter_metric_items(items, '目标转速1000rpm，超调小于1%，调整时间≤0.5s。')
        self.assertEqual(combos(result['items']), ['speed_overshoot', 'speed_settling_time'])

    def test_all_dropped_falls_back_to_speed_defaults(self):
        result = filter_metric_items([{'combo': 'iq_overshoot'}], '转速1000rpm')
        self.assertEqual(combos(result['items']),
                         ['speed_overshoot', 'speed_settling_time', 'speed_steady_state_error'])
        self.assertTrue(result['note'])

    def test_nothing_recognised_keeps_model_result(self):
        result = filter_metric_items(ALL_COMBOS[:2], '位置控制，定位误差<0.1°')
        self.assertEqual(combos(result['items']), combos(ALL_COMBOS[:2]))
        self.assertEqual(result['dropped'], [])

    def test_string_items_are_supported(self):
        result = filter_metric_items(['speed_overshoot', 'torque_overshoot'], '转速1000rpm')
        self.assertEqual(result['items'], ['speed_overshoot'])


class LogTests(unittest.TestCase):
    def test_log_written_beside_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            project_json = Path(tmp) / 'p.json'
            path = append_metric_analysis_log(project_json, {
                'user_input': '转速1000rpm', 'objective': 'o', 'replies': ['[...]'],
                'mentioned': {'speed'}, 'kept': ['speed_overshoot'], 'dropped': ['iq_overshoot'],
            })
            self.assertEqual(path, project_json.parent / 'log' / 'ui' / 'metric_analysis.log')
            text = path.read_text(encoding='utf-8')
            self.assertIn('模型返回 #1: [...]', text)
            self.assertIn('dropped: ["iq_overshoot"]', text)


if __name__ == '__main__':
    unittest.main()
