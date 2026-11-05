"""
result_charts.py — 右侧“仿真图表”面板。

四张图（2×2）：
  左上  速度响应波形 — 下拉选择方案：
          所有 candidate：各 candidate 本轮最佳那次的波形；
          单个 candidate：本轮每次迭代的波形（先后由浅到深，最佳加粗，已回退为虚线）。
  右上  分项指标热力图 — 跟随左上的方案选择；行=需求中的指标，格内为实测值/要求/得分。
  左下  参数调优变化量 — 下拉选择方案；基准为本轮第 1 次迭代的输入参数，终值为本轮最佳那次。
  右下  得分变化曲线 — 本轮全部方案的逐次总分与停止线。

数据直接读取 rounds/round_NN/candidates/candidate_XX/iteration_NNN 归档
（core/round_archive.py），每完成一次迭代即可显示，不必等本轮写出 round_feedback.json。
面板可见时每 3 s 检查一次归档是否有变化。绘制函数在 result_chart_plots.py。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import core.paths  # noqa: F401 — ensures repository roots are on sys.path

import matplotlib
matplotlib.use("Qt5Agg")
from matplotlib.backends.backend_qt5agg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from core import round_archive as ra
from panels import result_chart_plots as plots
from styles.fonts import configure_matplotlib_fonts
from styles.theme import current_theme

# ── 中文字体配置 ──────────────────────────────────────────────────────
configure_matplotlib_fonts(matplotlib)

POLL_INTERVAL_MS = 3000
ALL_CANDIDATES = ""


class _ChartCanvas(FigureCanvas):
    """matplotlib 画布；绘制交给 result_chart_plots 中的函数。"""

    def __init__(self, parent=None, figsize=(6, 3)):
        self._fig = Figure(figsize=figsize, dpi=100)
        super().__init__(self._fig)
        self.setParent(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(160)

    @property
    def fig(self) -> Figure:
        return self._fig

    def render(self, draw: Callable[..., None], *args, **kwargs) -> None:
        try:
            draw(self._fig, current_theme(), *args, **kwargs)
        except Exception as exc:  # 单张图出错不影响其余三张
            plots.show_message(self._fig, current_theme(), f"绘图出错：{type(exc).__name__}: {exc}")
        self.draw_idle()

    def show_empty(self, message: str = "暂无数据", title: str = "") -> None:
        plots.show_message(self._fig, current_theme(), message, title)
        self.draw_idle()


def _combo_qss() -> str:
    t = current_theme()
    return (
        f"QComboBox{{font-size:13px;padding:2px 8px;color:{t.text};background:{t.surface};"
        f"border:1px solid {t.border};border-radius:4px;}}"
        f"QComboBox:hover{{border-color:{t.border_strong};}}"
        f"QComboBox QAbstractItemView{{color:{t.text};background:{t.surface};"
        f"selection-background-color:{t.selection};}}"
    )


def _read_json(path: Path) -> dict[str, Any]:
    return ra.read_json(path)


def _extract_target_speed(project_json: Path) -> float | None:
    """从 user_requirement.json 或项目 JSON 的 targets/metrics 中提取目标转速(rad/s)。
    评价结果中已有目标值时以评价结果为准，这里只作兜底。"""
    req = _read_json(project_json.parent / "common" / "user_requirement.json")

    def _find_in(obj: dict[str, Any]) -> float | None:
        targets = obj.get("targets")
        if isinstance(targets, dict):
            for spec in targets.values():
                if isinstance(spec, dict):
                    tv = spec.get("target_value")
                    if isinstance(tv, (int, float)) and tv > 0:
                        return float(tv)
        metrics = obj.get("metrics")
        if isinstance(metrics, list):
            for m in metrics:
                if isinstance(m, dict) and "speed" in str(m.get("signal", "")).lower():
                    tv = m.get("target_value")
                    if isinstance(tv, (int, float)) and tv > 0:
                        return float(tv)
        return None

    return _find_in(req) or _find_in(_read_json(project_json))


class ResultChartsPanel(QWidget):
    """仿真结果可视化面板 — 2×2 四张图，放入右侧抽屉。"""

    def __init__(self, project_json_getter=None, parent=None):
        super().__init__(parent)
        self._project_json_getter = project_json_getter
        self._project_root: Path | None = None
        self._project_json: Path | None = None
        self._current_round: int = 0
        self._follow_latest = True
        self._running_round: int | None = None
        self._signature: tuple | None = None
        self._candidates: list[ra.CandidateRound] = []
        self._winner = ""
        self.setObjectName("resultChartsPanel")

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        # 标题行：标题 + 轮次下拉框
        header = QHBoxLayout()
        header.setContentsMargins(8, 4, 8, 4)
        header.setSpacing(8)
        self._title_label = QLabel("仿真结果图表")
        self._title_label.setObjectName("chartPanelTitle")
        self._title_label.setStyleSheet(
            f"QLabel#chartPanelTitle{{font-size:14px;font-weight:600;"
            f"color:{current_theme().muted};background:{current_theme().panel};border:none;}}"
        )
        header.addWidget(self._title_label)
        header.addStretch()
        self._round_combo = QComboBox()
        self._round_combo.setFixedHeight(28)
        self._round_combo.setMinimumWidth(160)
        self._round_combo.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self._round_combo.setStyleSheet(_combo_qss())
        self._round_combo.currentIndexChanged.connect(self._on_round_changed)
        header.addWidget(self._round_combo)
        header_widget = QWidget()
        header_widget.setLayout(header)
        outer_layout.addWidget(header_widget)

        # 2×2 网格：每格 = 小标题行（含下拉框）+ 画布
        grid = QGridLayout()
        grid.setContentsMargins(8, 4, 8, 8)
        grid.setSpacing(10)

        self.speed_chart = _ChartCanvas(self)
        self.metric_chart = _ChartCanvas(self)
        self.param_chart = _ChartCanvas(self)
        self.score_chart = _ChartCanvas(self)

        self._wave_combo = self._make_candidate_combo()
        self._wave_combo.currentIndexChanged.connect(self._on_wave_changed)
        self._param_combo = self._make_candidate_combo()
        self._param_combo.currentIndexChanged.connect(self._on_param_changed)

        grid.addWidget(self._cell("波形方案", self._wave_combo, self.speed_chart), 0, 0)
        grid.addWidget(self._cell("", None, self.metric_chart), 0, 1)
        grid.addWidget(self._cell("参数方案", self._param_combo, self.param_chart), 1, 0)
        grid.addWidget(self._cell("", None, self.score_chart), 1, 1)
        for i in range(2):
            grid.setRowStretch(i, 1)
            grid.setColumnStretch(i, 1)
        outer_layout.addLayout(grid)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_archive)
        self._poll_timer.start()

        self._show_empty_all()

    # ── 构件 ──────────────────────────────────────────────────────────

    @property
    def _charts(self) -> list[_ChartCanvas]:
        return [self.speed_chart, self.metric_chart, self.param_chart, self.score_chart]

    def _make_candidate_combo(self) -> QComboBox:
        combo = QComboBox()
        combo.setFixedHeight(26)
        combo.setMinimumWidth(150)
        combo.setStyleSheet(_combo_qss())
        return combo

    def _cell(self, caption: str, combo: QComboBox | None, chart: _ChartCanvas) -> QWidget:
        cell = QWidget(self)
        lay = QVBoxLayout(cell)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        if caption:
            label = QLabel(caption)
            label.setStyleSheet(f"font-size:12px;color:{current_theme().muted};background:transparent;border:none;")
            row.addWidget(label)
        row.addStretch()
        if combo is not None:
            row.addWidget(combo)
        holder = QWidget(cell)
        holder.setFixedHeight(28)
        holder.setLayout(row)
        lay.addWidget(holder)
        lay.addWidget(chart, 1)
        return cell

    # ── 对外接口（ui_main 调用）──────────────────────────────────────

    def reload_for_project(self):
        """读取项目数据并刷新全部图表（打开/切换项目、一轮结束后调用），切到最新一轮。"""
        self._running_round = None
        self._follow_latest = True
        self._load_project()

    def show_running(self, round_number: int = 1):
        """一轮调优开始：显示该轮已完成的迭代，之后每完成一次自动刷新。"""
        self._running_round = int(round_number)
        self._follow_latest = True
        self._load_project()

    # ── 加载与刷新 ────────────────────────────────────────────────────

    def _load_project(self) -> None:
        getter = self._project_json_getter
        project_json = getter() if callable(getter) else None
        project_json = Path(project_json) if project_json else None
        if project_json is None or not project_json.exists():
            self._project_root = self._project_json = None
            self._signature = None
            self._round_combo.blockSignals(True)
            self._round_combo.clear()
            self._round_combo.blockSignals(False)
            self._title_label.setText("仿真结果图表")
            self._show_empty_all()
            return
        if self._project_json != project_json:
            self._follow_latest = True
            self._current_round = 0
        self._project_json = project_json
        self._project_root = project_json.parent
        self._refresh()

    def _poll_archive(self) -> None:
        if self._project_root is None or not self.isVisible():
            return
        if ra.archive_signature(self._project_root) != self._signature:
            self._refresh()

    def showEvent(self, event):  # noqa: N802 — Qt override
        super().showEvent(event)
        QTimer.singleShot(0, self._poll_archive)

    def _available_rounds(self) -> list[int]:
        rounds = ra.list_rounds(self._project_root) if self._project_root else []
        if self._running_round and self._running_round not in rounds:
            rounds = sorted(rounds + [self._running_round])
        return rounds

    def _refresh(self) -> None:
        root = self._project_root
        if root is None:
            return
        self._signature = ra.archive_signature(root)
        rounds = self._available_rounds()
        if not rounds:
            self._round_combo.blockSignals(True)
            self._round_combo.clear()
            self._round_combo.blockSignals(False)
            self._title_label.setText("仿真结果图表")
            self._show_empty_all("暂无仿真结果")
            return
        latest = rounds[-1]
        if self._follow_latest or self._current_round not in rounds:
            self._current_round = latest
            self._follow_latest = True
        if self._running_round and ra.round_finished(root, self._running_round):
            self._running_round = None
        self._rebuild_round_combo(rounds, latest)
        self._reload_charts()

    def _round_status(self, rn: int) -> str:
        if self._running_round == rn:
            return "● 运行中"
        if self._project_root and not ra.round_finished(self._project_root, rn):
            return "未完成"
        return ""

    def _rebuild_round_combo(self, rounds: list[int], latest: int) -> None:
        self._round_combo.blockSignals(True)
        try:
            self._round_combo.clear()
            status = self._round_status(latest)
            self._round_combo.addItem(f"当前 (Round {latest}{' · ' + status if status else ''})", latest)
            for r in sorted(rounds, reverse=True):
                if r != latest:
                    self._round_combo.addItem(f"Round {r} (历史)", r)
            idx = self._round_combo.findData(self._current_round)
            self._round_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self._round_combo.blockSignals(False)

    def _on_round_changed(self, index: int):
        if index < 0 or self._project_root is None:
            return
        selected = self._round_combo.currentData()
        if selected is None:
            return
        self._follow_latest = index == 0
        if selected != self._current_round:
            self._current_round = int(selected)
            self._reload_charts()

    def _rebuild_candidate_combos(self) -> None:
        ids = [c.candidate_id for c in self._candidates]
        wave_sel = self._wave_combo.currentData()
        param_sel = self._param_combo.currentData()
        for combo in (self._wave_combo, self._param_combo):
            combo.blockSignals(True)
            combo.clear()
        self._wave_combo.addItem("所有 candidate", ALL_CANDIDATES)
        for cid in ids:
            self._wave_combo.addItem(cid, cid)
            self._param_combo.addItem(cid, cid)
        idx = self._wave_combo.findData(wave_sel) if wave_sel is not None else -1
        self._wave_combo.setCurrentIndex(idx if idx >= 0 else 0)
        default_param = param_sel if param_sel in ids else (self._winner if self._winner in ids else (ids[0] if ids else None))
        idx = self._param_combo.findData(default_param) if default_param is not None else -1
        self._param_combo.setCurrentIndex(idx if idx >= 0 else 0)
        for combo in (self._wave_combo, self._param_combo):
            combo.blockSignals(False)

    def _reload_charts(self) -> None:
        root = self._project_root
        if root is None:
            return
        rn = self._current_round
        self._candidates = ra.load_round(root, rn)
        self._winner = ra.winner_id(root, rn, self._candidates)
        self._overall_min, self._metric_min = ra.stop_thresholds(self._project_json)
        self._fallback_target = _extract_target_speed(self._project_json) if self._project_json else None

        latest = self._available_rounds()[-1] if self._available_rounds() else rn
        status = self._round_status(rn)
        kind = "当前" if rn == latest else "历史"
        self._title_label.setText(f"仿真结果图表  —  Round {rn} ({kind}){'  ' + status if status else ''}")

        self._rebuild_candidate_combos()
        if not self._candidates:
            msg = (f"第 {rn} 轮正在运行，完成第一次迭代后显示" if self._running_round == rn
                   else f"第 {rn} 轮没有可显示的数据")
            self._show_empty_all(msg)
            return
        self._draw_wave_and_metrics()
        self._draw_params()
        self.score_chart.render(plots.plot_score_trend, self._candidates, self._overall_min, self._winner)

    # ── 下拉框联动 ────────────────────────────────────────────────────

    def _selected_candidate(self, combo: QComboBox) -> ra.CandidateRound | None:
        cid = combo.currentData()
        return next((c for c in self._candidates if c.candidate_id == cid), None)

    def _on_wave_changed(self, index: int):
        if index < 0 or not self._candidates:
            return
        cid = self._wave_combo.currentData()
        if cid and cid != self._param_combo.currentData():
            idx = self._param_combo.findData(cid)
            if idx >= 0:
                self._param_combo.blockSignals(True)
                self._param_combo.setCurrentIndex(idx)
                self._param_combo.blockSignals(False)
                self._draw_params()
        self._draw_wave_and_metrics()

    def _on_param_changed(self, index: int):
        if index >= 0 and self._candidates:
            self._draw_params()

    # ── 绘制 ──────────────────────────────────────────────────────────

    def _draw_wave_and_metrics(self) -> None:
        cand = self._selected_candidate(self._wave_combo)
        if cand is None:
            self.speed_chart.render(plots.plot_speed_all, self._candidates, self._winner, self._fallback_target)
            self.metric_chart.render(plots.plot_metric_heatmap,
                                     plots.heatmap_columns_all(self._candidates, self._winner),
                                     self._metric_min, "各方案最佳")
        else:
            self.speed_chart.render(plots.plot_speed_single, cand, self._fallback_target)
            self.metric_chart.render(plots.plot_metric_heatmap, plots.heatmap_columns_single(cand),
                                     self._metric_min, f"{plots.short_id(cand.candidate_id)} 逐次")

    def _draw_params(self) -> None:
        cand = self._selected_candidate(self._param_combo)
        if cand is None:
            self.param_chart.show_empty("本轮还没有方案", "参数调优变化量")
            return
        subject = plots.short_id(cand.candidate_id)
        if cand.legacy:
            deltas = ra.legacy_parameter_deltas(self._project_root, self._current_round, cand.candidate_id)
            self.param_chart.render(plots.plot_param_delta, deltas, subject, "生成初值 → 最终（旧版归档）")
            return
        deltas, base, best = ra.parameter_deltas(cand)
        empty = ""
        if not cand.iterations:
            empty = "本轮还没有迭代记录"
        elif best is None:
            empty = "本轮还没有成功评价的迭代"
        elif base is None or not best.parameters:
            empty = "迭代归档中没有输入参数"
        elif best.iteration_id == base.iteration_id:
            empty = f"本轮最佳为{best.label}（即基准），参数尚无变化"
        note = f"{base.label} → {best.label} ★" if base and best else ""
        self.param_chart.render(plots.plot_param_delta, deltas, subject, note, empty)

    def _show_empty_all(self, msg: str = "请先打开项目并运行仿真") -> None:
        for chart in self._charts:
            chart.show_empty(msg)
