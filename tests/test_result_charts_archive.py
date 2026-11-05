"""仿真图表：逐次迭代归档读取与四张图的绘制（不需要 Qt）。"""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'Generate/ui'))

import matplotlib  # noqa: E402
matplotlib.use('Agg')
from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

from core import round_archive as ra  # noqa: E402
from panels import result_chart_plots as plots  # noqa: E402

THEME = SimpleNamespace(name='light', surface='#ffffff', text='#1f2937', muted='#64748b',
                        border='#e2e8f0', border_strong='#94a3b8')
DARK = SimpleNamespace(name='dark', surface='#1e2027', text='#d1d5db', muted='#9ca3af',
                       border='#2f333d', border_strong='#4b5563')
TARGET = 104.71975511965977


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def evaluation(score, overshoot=0.02, settle=0.6, sse=1.5, settle_score=60.0):
    def metric(index, name, value, unit, score_, good, extra=None):
        return {'status': 'ok', 'metric_name': name, 'resolved_metric_name': name, 'metric_index': index,
                'signal': 'rotor_speed_rad_s', 'target_value': TARGET, 'unit': unit, 'value': value,
                'optimization_direction': 'minimize', 'score_status': 'scored', 'score': score_,
                'extra': dict({'good_threshold': good}, **(extra or {}))}
    return {'status': 'ok', 'overall_score': score, 'metrics': {
        'speed_overshoot': metric(0, 'overshoot', overshoot, 'ratio', 90.0, 0.03, {'normalize': True}),
        'speed_settling_time': metric(1, 'settling_time', settle, 's', settle_score, 0.5, {'tolerance_ratio': 0.05}),
        'speed_steady_state_error': metric(2, 'steady_state_error', sse, 'value', 79.97, 2.0943951023931953),
    }}


def processed(final=TARGET, enable=0.4):
    time = [i * 0.005 for i in range(481)]
    values = [0.0 if t < enable else min(final, final * (t - enable) / 0.3) for t in time]
    return {'status': 'done', 'signals': {'rotor_speed_rad_s': {'time': time, 'values': values},
                                          'rotor_angle_rad': {'time': time, 'values': values}}}


def add_iteration(cand: Path, index: int, status='completed', score=None, params=None, rolled_back=False,
                  wave=True, enable_ms=403, evaluation_data=None):
    folder = cand / f'iteration_{index:03d}'
    record = {'schema_version': 1, 'iteration_id': folder.name, 'turn': index, 'status': status}
    if score is not None:
        record['overall_score'] = score
    if status != 'running':
        record['parameters_rolled_back'] = rolled_back
    write_json(folder / 'iteration.json', record)
    if params is not None:
        write_json(folder / 'parameters.json', params)
    if status == 'completed':
        write_json(folder / 'log/evaluation_result.json', evaluation_data or evaluation(score))
        if wave:
            write_json(folder / 'log/simulation/processed.json', processed())
        (folder / 'log/build').mkdir(parents=True, exist_ok=True)
        (folder / 'log/build/run_exe.log').write_text(
            '[MotorAI] SIL state reporting on\r\n'
            f'[MotorAI] t={enable_ms} ms: output enabled (CiA402 OPERATION_ENABLED)\r\n', encoding='utf-8')
    return folder


class ArchiveFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'proj'
        write_json(self.root / 'proj.json', {'stop_conditions': {'overall_score_min': 90, 'metric_score_min': 75}})
        r1 = self.root / 'rounds/round_01/candidates'
        c1, c2 = r1 / 'candidate_01', r1 / 'candidate_02'
        add_iteration(c1, 1, score=40.0, params={'VEL_KP': 2.0, 'VEL_KI': 1.0, 'ZERO_P': 0.0, 'NAME': 'x'})
        add_iteration(c1, 2, score=70.0, params={'VEL_KP': 3.0, 'VEL_KI': 1.0, 'ZERO_P': 0.5})
        add_iteration(c1, 3, score=55.0, params={'VEL_KP': 5.0, 'VEL_KI': 2.0, 'ZERO_P': 0.5}, rolled_back=True)
        add_iteration(c1, 4, status='failed')
        add_iteration(c1, 5, status='running')
        add_iteration(c2, 1, score=80.0, params={'TARGET_WC': 10.0})
        add_iteration(c2, 2, score=80.0, params={'TARGET_WC': 12.0})  # 并列：取最早一次
        # 提前生成的下一轮策略目录：没有任何迭代，不应列出
        write_json(self.root / 'rounds/round_02/candidate_profiles.json', {})
        (self.root / 'rounds/round_02/candidates/candidate_01').mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def candidates(self, rn=1):
        return {c.candidate_id: c for c in ra.load_round(self.root, rn)}


class RoundArchiveTests(ArchiveFixture):
    def test_rounds_listed_before_feedback_but_not_strategy_only_dirs(self):
        self.assertEqual(ra.list_rounds(self.root), [1])
        self.assertFalse(ra.round_finished(self.root, 1))
        write_json(self.root / 'rounds/round_01/round_feedback.json', {'winner': {'candidate_id': 'candidate_02'}})
        add_iteration(self.root / 'rounds/round_02/candidates/candidate_01', 1, score=60.0)
        self.assertEqual(ra.list_rounds(self.root), [1, 2])
        self.assertTrue(ra.round_finished(self.root, 1))

    def test_iteration_records_and_best(self):
        c1 = self.candidates()['candidate_01']
        self.assertEqual([it.status for it in c1.iterations],
                         ['completed', 'completed', 'completed', 'failed', 'running'])
        self.assertEqual(c1.best.iteration_id, 'iteration_002')
        self.assertTrue(c1.iterations[2].rolled_back)
        self.assertTrue(c1.iterations[3].failed)
        self.assertIsNone(c1.iterations[3].processed_path)
        self.assertAlmostEqual(c1.iterations[0].enable_time_s, 0.403)
        self.assertEqual(c1.iterations[1].status_text(), '70.0分')
        self.assertEqual(c1.iterations[3].status_text(), '失败')
        self.assertEqual(self.candidates()['candidate_02'].best.iteration_id, 'iteration_001')

    def test_parameter_deltas_from_first_input_to_best(self):
        deltas, base, best = ra.parameter_deltas(self.candidates()['candidate_01'])
        self.assertEqual((base.iteration_id, best.iteration_id), ('iteration_001', 'iteration_002'))
        by_name = {d.name: d for d in deltas}
        self.assertNotIn('NAME', by_name)
        self.assertAlmostEqual(by_name['VEL_KP'].pct, 50.0)
        self.assertFalse(by_name['VEL_KI'].changed)
        self.assertIsNone(by_name['ZERO_P'].pct)
        self.assertTrue(by_name['ZERO_P'].changed)

    def test_metric_cells_and_settling_info(self):
        best = self.candidates()['candidate_01'].best
        cells = ra.metric_cells(best.evaluation)
        self.assertEqual([c.label for c in sorted(cells.values(), key=lambda c: c.order)],
                         ['转速超调', '转速调整时间', '转速稳态误差'])
        self.assertEqual(cells['speed_overshoot'].requirement, '≤ 3 %')
        self.assertEqual(cells['speed_overshoot'].value_text, '2.0 %')
        self.assertEqual(cells['speed_settling_time'].requirement, '≤ 0.5 s')
        self.assertEqual(cells['speed_settling_time'].value_text, '0.600 s')
        self.assertEqual(cells['speed_steady_state_error'].requirement, '≤ 2.09 rad/s')
        settle, tol, target = ra.settling_info(best.evaluation)
        self.assertEqual((settle, tol), (0.6, 0.05))
        self.assertAlmostEqual(target, TARGET)

    def test_metric_error_cell(self):
        data = evaluation(50.0)
        data['metrics']['speed_settling_time'].update(status='error', value=None, score=None, score_status='error')
        cell = ra.metric_cells(data)['speed_settling_time']
        self.assertEqual((cell.status, cell.value_text, cell.score), ('error', '报错', None))

    def test_signature_changes_when_iteration_lands(self):
        before = ra.archive_signature(self.root)
        add_iteration(self.root / 'rounds/round_01/candidates/candidate_02', 3, score=90.0)
        self.assertNotEqual(before, ra.archive_signature(self.root))

    def test_thresholds_and_winner(self):
        self.assertEqual(ra.stop_thresholds(self.root / 'proj.json'), (90.0, 75.0))
        self.assertEqual(ra.stop_thresholds(None), (85.0, 80.0))
        cands = ra.load_round(self.root, 1)
        self.assertEqual(ra.winner_id(self.root, 1, cands), 'candidate_02')
        write_json(self.root / 'rounds/round_01/round_feedback.json', {'winner': {'candidate_id': 'candidate_01'}})
        self.assertEqual(ra.winner_id(self.root, 1, cands), 'candidate_01')


class LegacyLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for base in (self.root / 'rounds/round_01/candidates/candidate_01', self.root / 'candidates/candidate_01'):
            write_json(base / 'log/optimize/simulation/processed.json', processed())
            write_json(base / 'log/optimize/evaluation_result.json', evaluation(33.0))
        for rn in (1, 2):
            write_json(self.root / f'rounds/round_{rn:02d}/round_feedback.json', {
                'winner': {'candidate_id': 'candidate_01'},
                'candidates': [{'candidate_id': 'candidate_01', 'final_parameters': [
                    {'name': 'VEL_KP', 'initial_value': 2.0, 'final_value': 3.0, 'delta_pct': 50.0}]}]})

    def tearDown(self):
        self.tmp.cleanup()

    def test_backed_up_round_and_last_round_from_workspace(self):
        self.assertEqual(ra.list_rounds(self.root), [1, 2])
        for rn in (1, 2):
            cands = ra.load_round(self.root, rn)
            self.assertEqual(len(cands), 1)
            self.assertTrue(cands[0].legacy)
            self.assertEqual(cands[0].best.score, 33.0)
            self.assertEqual(cands[0].best.label, '最终')
        deltas = ra.legacy_parameter_deltas(self.root, 1, 'candidate_01')
        self.assertEqual([(d.name, d.pct) for d in deltas], [('VEL_KP', 50.0)])


class PlotTests(ArchiveFixture):
    def render(self, func, *args, theme=THEME):
        fig = Figure(figsize=(6, 4))
        FigureCanvasAgg(fig)
        func(fig, theme, *args)
        fig.canvas.draw()  # 走一遍真实渲染与排版
        return fig

    @staticmethod
    def texts(fig):
        out = []
        for ax in fig.axes:
            out += [t.get_text() for t in ax.texts]
            out += [ax.get_title(loc) for loc in ('left', 'right')]
            leg = ax.get_legend()
            if leg:
                out += [t.get_text() for t in leg.get_texts()]
            out += [t.get_text() for t in ax.get_xticklabels() + ax.get_yticklabels()]
        return out

    def test_speed_single_draws_each_iteration_with_wave(self):
        c1 = self.candidates()['candidate_01']
        for theme in (THEME, DARK):
            fig = self.render(plots.plot_speed_single, c1, None, theme=theme)
            labels = [ln.get_label() for ln in fig.axes[0].get_lines() if not ln.get_label().startswith('_')]
            self.assertIn('第2次 · 70.0分 ★', labels)
            self.assertIn('第3次 · 55.0分（已回退）', labels)
            self.assertEqual(sum(lbl.startswith('第') for lbl in labels), 3)
            self.assertEqual(fig.axes[0].get_title(loc='right'), '')
            self.assertFalse(fig.axes[0].texts)
            self.assertTrue(all(ln.get_marker() == 'None' for ln in fig.axes[0].get_lines()))
        dashed = [ln for ln in fig.axes[0].get_lines() if ln.get_label().endswith('（已回退）')]
        self.assertEqual(dashed[0].get_linestyle(), '--')

    def test_speed_all_uses_each_best(self):
        cands = ra.load_round(self.root, 1)
        fig = self.render(plots.plot_speed_all, cands, 'candidate_02', None)
        labels = [ln.get_label() for ln in fig.axes[0].get_lines() if not ln.get_label().startswith('_')]
        self.assertIn('C01 · 第2次 · 70.0分', labels)
        self.assertIn('C02 · 第1次 · 80.0分 ★', labels)
        self.assertEqual(fig.axes[0].get_title(loc='right'), '')
        self.assertTrue(all(ln.get_marker() == 'None' for ln in fig.axes[0].get_lines()))

    def test_heatmap_columns_and_threshold_rounding(self):
        c1 = self.candidates()['candidate_01']
        cols = plots.heatmap_columns_single(c1)
        self.assertEqual(len(cols), 5)
        self.assertTrue(cols[1]['highlight'])
        fig = self.render(plots.plot_metric_heatmap, cols, 80.0, 'C01 逐次')
        text = self.texts(fig)
        self.assertEqual(fig.axes[0].get_title(loc='right'), '')
        self.assertIn('1.5 rad/s\n79.9分', text)  # 79.97 不显示成“80分”，也没有 ✓
        self.assertIn('2.0 %\n90分 ✓', text)
        fig = self.render(plots.plot_metric_heatmap, plots.heatmap_columns_all(ra.load_round(self.root, 1)), 80.0)
        self.assertTrue(any('C02 · 第1次' in t for t in self.texts(fig)))

    def test_param_and_score_charts(self):
        c1 = self.candidates()['candidate_01']
        deltas, base, best = ra.parameter_deltas(c1)
        fig = self.render(plots.plot_param_delta, deltas, 'C01', f'{base.label} → {best.label} ★')
        text = self.texts(fig)
        self.assertIn('+50.0%', text)
        self.assertIn('初值为 0', text)
        self.assertTrue(any('VEL_KP\n2 → 3' == t for t in text))
        self.assertEqual(fig.axes[0].get_title(loc='right'), '')
        fig = self.render(plots.plot_score_trend, ra.load_round(self.root, 1), 90.0)
        text = ' '.join(self.texts(fig))
        self.assertEqual(fig.axes[0].get_title(loc='right'), '')
        self.assertTrue(any(list(ln.get_ydata()) == [90.0, 90.0] and ln.get_linestyle() == '--'
                            for ln in fig.axes[0].get_lines()))
        self.assertIn('已回退', text)
        self.assertIn('失败/中断', text)

    def test_empty_states(self):
        empty = ra.CandidateRound('candidate_09', self.root, [])
        self.assertIn('本轮还没有迭代记录', ' '.join(self.texts(self.render(plots.plot_speed_single, empty))))
        self.assertIn('本轮还没有评价结果', ' '.join(self.texts(self.render(plots.plot_metric_heatmap, [], 80.0))))
        self.assertIn('本轮还没有方案', ' '.join(self.texts(self.render(plots.plot_score_trend, [], 85.0))))
        legacy = ra.CandidateRound('candidate_01', self.root, [], legacy=True)
        self.assertIn('旧版归档', ' '.join(self.texts(self.render(plots.plot_score_trend, [legacy], 85.0))))


if __name__ == '__main__':
    unittest.main()
