"""result_chart_plots.py — 仿真图表的绘制函数（纯 matplotlib，不依赖 Qt）。

每个函数接收一个 matplotlib Figure 和主题对象（需要 name / surface / text /
muted / border 属性，即 styles.theme.Theme），由 result_charts.py 的画布调用；
测试时可以直接在 Agg 后端上调用。
"""

from __future__ import annotations

import math
from typing import Any, Iterable

from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

from core.round_archive import (
    SPEED_SIGNAL,
    CandidateRound,
    IterationRecord,
    MetricCell,
    ParameterDelta,
    load_signal,
    metric_cells,
    settling_info,
)

# 候选方案配色：按编号固定分配（颜色跟随方案，不随排名变化）。
# 取自 dataviz 参考调色板，相邻色在色觉异常模拟下仍可区分；亮/暗主题各一套。
_CANDIDATE_LIGHT = ("#2a78d6", "#eb6834", "#1baf7a", "#eda100",
                    "#e87ba4", "#008300", "#6250d6", "#e34948")
_CANDIDATE_DARK = ("#3987e5", "#d95926", "#199e70", "#c98500",
                   "#d55181", "#008300", "#9085e9", "#e66767")
# 状态色（分项得分达标/接近/未达标），只用于热力图格子底色，且格内总有数字
_STATUS = {"good": "#0ca30c", "warning": "#fab219", "critical": "#d03b3b"}
# 参数变化：增大/减小（发散配色两极）
_DIVERGING_LIGHT = ("#2a78d6", "#e34948")
_DIVERGING_DARK = ("#3987e5", "#e66767")


# ══════════════════════════════════════════════════════════════════════
# 通用工具
# ══════════════════════════════════════════════════════════════════════

def _is_dark(theme: Any) -> bool:
    return str(getattr(theme, "name", "light")) == "dark"


def _tok(theme: Any, name: str, default: str) -> str:
    return str(getattr(theme, name, default) or default)


def candidate_number(cid: str) -> int:
    digits = "".join(ch for ch in str(cid) if ch.isdigit())
    return int(digits) if digits else 1


def short_id(cid: str) -> str:
    """candidate_01 → C01"""
    digits = "".join(ch for ch in str(cid) if ch.isdigit())
    return f"C{digits}" if str(cid).startswith("candidate_") and digits else str(cid)


def candidate_color(cid: str, theme: Any = None) -> str:
    palette = _CANDIDATE_DARK if _is_dark(theme) else _CANDIDATE_LIGHT
    return palette[(candidate_number(cid) - 1) % len(palette)]


def _hex_to_rgb(color: str) -> tuple[float, float, float]:
    c = color.lstrip("#")
    return tuple(int(c[i:i + 2], 16) / 255.0 for i in (0, 2, 4))  # type: ignore[return-value]


def mix(color: str, background: str, amount: float) -> str:
    """amount=1 → color，amount=0 → background。"""
    a, b = _hex_to_rgb(color), _hex_to_rgb(background)
    rgb = [amount * x + (1.0 - amount) * y for x, y in zip(a, b)]
    return "#" + "".join(f"{round(max(0.0, min(1.0, v)) * 255):02x}" for v in rgb)


def _fmt_num(value: float) -> str:
    if value == 0:
        return "0"
    if abs(value) >= 100:
        return f"{value:.0f}"
    return f"{value:.3g}"


def _prepare(fig: Figure, theme: Any):
    fig.clf()
    surface = _tok(theme, "surface", "#ffffff")
    fig.patch.set_facecolor(surface)
    ax = fig.add_subplot(111)
    ax.set_facecolor(surface)
    text, border = _tok(theme, "text", "#1f2937"), _tok(theme, "border", "#e2e8f0")
    ax.tick_params(colors=text, labelsize=8)
    for spine in ax.spines.values():
        spine.set_color(border)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    return ax


def _titles(ax, theme: Any, main: str) -> None:
    ax.set_title(main, loc="left", fontsize=11, fontweight="bold", color=_tok(theme, "text", "#1f2937"))


def _legend(ax, theme: Any, handles=None, labels=None, loc: str = "lower right") -> None:
    kwargs: dict[str, Any] = {}
    if handles is not None:
        kwargs["handles"] = handles
        if labels is not None:
            kwargs["labels"] = labels
    count = len(handles) if handles is not None else len(ax.get_legend_handles_labels()[0])
    leg = ax.legend(loc=loc, fontsize=7.5, ncol=2 if count > 7 else 1, framealpha=0.88,
                    facecolor=_tok(theme, "surface", "#ffffff"),
                    edgecolor=_tok(theme, "border", "#e2e8f0"),
                    labelcolor=_tok(theme, "text", "#1f2937"), **kwargs)
    leg.set_zorder(20)


def _finish(fig: Figure) -> None:
    # 用布局引擎而不是一次性 tight_layout：Qt 画布改变尺寸后每次重绘都重新排版。
    try:
        fig.set_layout_engine("tight", pad=0.6)
    except (AttributeError, TypeError, ValueError):
        try:
            fig.tight_layout(pad=0.6)
        except Exception:
            pass


def show_message(fig: Figure, theme: Any, message: str, title: str = "") -> None:
    ax = _prepare(fig, theme)
    if title:
        _titles(ax, theme, title)
    ax.text(0.5, 0.5, message, transform=ax.transAxes, ha="center", va="center",
            fontsize=11, color=_tok(theme, "muted", "#94a3b8"), wrap=True)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    _finish(fig)


# ══════════════════════════════════════════════════════════════════════
# 图 1：速度响应波形
# ══════════════════════════════════════════════════════════════════════

class _SpeedFrame:
    """收集曲线范围、目标值和使能时刻，最后统一画参考线并设定纵轴。"""

    def __init__(self, fallback_target: float | None):
        self.target = fallback_target
        self.tol: float | None = None
        self.enable_t: float | None = None
        self.t0: float | None = None
        self.vmin, self.vmax = 0.0, 0.0
        self.drawn = 0

    def take(self, it: IterationRecord, t: list[float], v: list[float]) -> None:
        _, tol, target = settling_info(it.evaluation)
        if target is not None:
            self.target = target
        if tol is not None and self.tol is None:
            self.tol = tol
        if self.enable_t is None and it.enable_time_s is not None:
            self.enable_t = it.enable_time_s
        self.t0 = t[0] if self.t0 is None else min(self.t0, t[0])
        self.vmin, self.vmax = min(self.vmin, min(v)), max(self.vmax, max(v))
        self.drawn += 1

    def decorate(self, ax, theme: Any) -> None:
        """画目标线、容差带和使能前阴影。"""
        muted = _tok(theme, "muted", "#64748b")
        text = _tok(theme, "text", "#1f2937")
        if self.enable_t is not None and self.t0 is not None and self.enable_t > self.t0:
            ax.axvspan(self.t0, self.enable_t, color=muted, alpha=0.10, lw=0, zorder=0)
        if self.target is not None and self.target != 0:
            tol = self.tol if self.tol is not None else 0.05
            band = abs(self.target) * tol
            ax.axhspan(self.target - band, self.target + band, color=muted, alpha=0.12, lw=0, zorder=0,
                       label=f"目标 ±{tol * 100:.0f}%")
            ax.axhline(self.target, color=text, ls="--", lw=1.0, alpha=0.7, zorder=1,
                       label=f"目标 {self.target:.1f} rad/s")
            span = abs(self.target)
            hi = max(self.target + band * 3, self.vmax + 0.05 * span)
            lo = min(0.0, self.vmin - 0.05 * span)
            ax.set_ylim(max(lo, -0.3 * span), min(hi, self.target + 0.5 * span))


def _speed_axes(ax, theme: Any) -> None:
    text, border = _tok(theme, "text", "#1f2937"), _tok(theme, "border", "#e2e8f0")
    ax.set_xlabel("时间 (s)", color=text, fontsize=9)
    ax.set_ylabel("转速 (rad/s)", color=text, fontsize=9)
    ax.grid(True, alpha=0.35, color=border, lw=0.8)


def _join_notes(notes: Iterable[str], limit: int = 2) -> str:
    notes = [n for n in notes if n]
    if len(notes) > limit:
        return "、".join(notes[:limit]) + f" 等 {len(notes)} 项"
    return "、".join(notes)


def plot_speed_single(fig: Figure, theme: Any, cand: CandidateRound,
                      fallback_target: float | None = None) -> None:
    """单个 candidate：本轮每次迭代一条曲线，先后由浅到深，最佳加粗，已回退为虚线。"""
    title = f"速度响应波形 · {short_id(cand.candidate_id)} 逐次"
    if not cand.iterations:
        show_message(fig, theme, "本轮还没有迭代记录", title)
        return
    ax = _prepare(fig, theme)
    surface = _tok(theme, "surface", "#ffffff")
    base = candidate_color(cand.candidate_id, theme)
    best = cand.best
    frame = _SpeedFrame(fallback_target)
    with_wave = []
    no_wave: list[str] = []
    for it in cand.iterations:
        t, v = load_signal(it.processed_path, SPEED_SIGNAL)
        if t:
            with_wave.append((it, t, v))
        elif it.status == "running":
            no_wave.append(f"{it.label}运行中")
        else:
            no_wave.append(f"{it.label}无波形")
    if not with_wave:
        show_message(fig, theme, "本轮还没有可显示的波形\n" + _join_notes(no_wave, 4), title)
        return
    n = len(with_wave)
    lightest = 0.5 if _is_dark(theme) else 0.38  # 最早一次也要和底色拉开
    for k, (it, t, v) in enumerate(with_wave):
        is_best = best is not None and it.iteration_id == best.iteration_id
        frac = 1.0 if n == 1 else lightest + (1.0 - lightest) * k / (n - 1)
        color = base if is_best else mix(base, surface, frac)
        label = f"{it.label} · {it.status_text()}"
        if is_best:
            label += " ★"
        if it.rolled_back:
            label += "（已回退）"
        frame.take(it, t, v)
        ax.plot(t, v, color=color, lw=2.6 if is_best else 1.4, ls="--" if it.rolled_back else "-",
                label=label, zorder=6 if is_best else 3 + k * 0.01, alpha=1.0)
    frame.decorate(ax, theme)
    _speed_axes(ax, theme)
    _titles(ax, theme, title)
    _legend(ax, theme)
    _finish(fig)


def plot_speed_all(fig: Figure, theme: Any, candidates: list[CandidateRound], winner: str = "",
                   fallback_target: float | None = None) -> None:
    """所有 candidate：每个 candidate 本轮最佳那次。"""
    title = "速度响应波形 · 各方案最佳"
    if not candidates:
        show_message(fig, theme, "本轮还没有方案", title)
        return
    ax = _prepare(fig, theme)
    frame = _SpeedFrame(fallback_target)
    missing: list[str] = []
    for cand in candidates:
        best = cand.best
        t, v = load_signal(best.processed_path, SPEED_SIGNAL) if best else ([], [])
        if not t:
            missing.append(f"{short_id(cand.candidate_id)}无有效波形")
            continue
        color = candidate_color(cand.candidate_id, theme)
        is_winner = cand.candidate_id == winner
        label = f"{short_id(cand.candidate_id)} · {best.label} · {best.status_text()}" + (" ★" if is_winner else "")
        frame.take(best, t, v)
        ax.plot(t, v, color=color, lw=2.6 if is_winner else 1.6, label=label, zorder=6 if is_winner else 4)
    if frame.drawn == 0:
        show_message(fig, theme, "本轮还没有成功评价的迭代\n" + _join_notes(missing, 4), title)
        return
    frame.decorate(ax, theme)
    _speed_axes(ax, theme)
    _titles(ax, theme, title)
    _legend(ax, theme)
    _finish(fig)


# ══════════════════════════════════════════════════════════════════════
# 图 2：分项指标热力图
# ══════════════════════════════════════════════════════════════════════

def heatmap_columns_single(cand: CandidateRound) -> list[dict[str, Any]]:
    best = cand.best
    cols = []
    for it in cand.iterations:
        is_best = best is not None and it.iteration_id == best.iteration_id
        cols.append({
            "header": f"{it.label}{' ★' if is_best else ''}\n{it.status_text()}",
            "highlight": is_best,
            "cells": metric_cells(it.evaluation) if it.evaluation else {},
        })
    return cols


def heatmap_columns_all(candidates: list[CandidateRound], winner: str = "") -> list[dict[str, Any]]:
    cols = []
    for cand in candidates:
        best = cand.best
        sid = short_id(cand.candidate_id)
        is_winner = cand.candidate_id == winner
        if best is None:
            cols.append({"header": f"{sid}\n无有效评价", "highlight": False, "cells": {}})
            continue
        cols.append({
            "header": f"{sid} · {best.label}{' ★' if is_winner else ''}\n{best.status_text()}",
            "highlight": is_winner,
            "cells": metric_cells(best.evaluation),
        })
    return cols


def _score_text(score: float) -> str:
    """整数分直接显示；否则向下取一位小数，避免 79.97 显示成“80分”却没有达标。"""
    if abs(score - round(score)) < 1e-6:
        return f"{round(score):.0f}"
    return f"{math.floor(score * 10) / 10:.1f}"


def _cell_fill(theme: Any, cell: MetricCell | None, metric_min: float) -> str:
    surface = _tok(theme, "surface", "#ffffff")
    dark = _is_dark(theme)
    if cell is None or cell.score is None:
        return mix(_tok(theme, "muted", "#64748b"), surface, 0.22 if dark else 0.14)
    if cell.score >= metric_min:
        key = "good"
    elif cell.score >= metric_min - 20:
        key = "warning"
    else:
        key = "critical"
    return mix(_STATUS[key], surface, 0.42 if dark else 0.30)


def plot_metric_heatmap(fig: Figure, theme: Any, columns: list[dict[str, Any]], metric_min: float,
                        subject: str = "") -> None:
    """行=需求中的指标，列=迭代（单方案）或各方案最佳（所有方案）；格内为实测值与得分。"""
    title = "分项指标" + (f" · {subject}" if subject else "")
    rows: dict[str, MetricCell] = {}
    for col in columns:
        for key, cell in sorted(col["cells"].items(), key=lambda kv: kv[1].order):
            if key not in rows or (not rows[key].requirement and cell.requirement):
                rows[key] = cell
    if not columns or not rows:
        show_message(fig, theme, "本轮还没有评价结果", title)
        return
    ax = _prepare(fig, theme)
    text = _tok(theme, "text", "#1f2937")
    surface = _tok(theme, "surface", "#ffffff")
    row_keys = sorted(rows, key=lambda k: rows[k].order)
    ncol, nrow = len(columns), len(row_keys)
    fs = 9 if ncol <= 4 else 8 if ncol <= 6 else 7 if ncol <= 8 else 6.5
    gap = 0.04
    for j, col in enumerate(columns):
        for i, key in enumerate(row_keys):
            cell = col["cells"].get(key)
            ax.add_patch(Rectangle((j + gap, i + gap), 1 - 2 * gap, 1 - 2 * gap,
                                   facecolor=_cell_fill(theme, cell, metric_min),
                                   edgecolor=text if col["highlight"] else surface,
                                   lw=1.2 if col["highlight"] else 0.0))
            if cell is None:
                label = "—"
            elif cell.score is None:
                label = cell.value_text if cell.status != "error" else "报错"
            else:
                mark = " ✓" if cell.score >= metric_min else ""
                label = f"{cell.value_text}\n{_score_text(cell.score)}分{mark}"
            ax.text(j + 0.5, i + 0.5, label, ha="center", va="center", fontsize=fs, color=text,
                    linespacing=1.25)
    ax.set_xlim(0, ncol)
    ax.set_ylim(nrow, 0)
    ax.xaxis.tick_top()
    ax.set_xticks([j + 0.5 for j in range(ncol)])
    ax.set_xticklabels([c["header"] for c in columns], fontsize=fs, color=text, linespacing=1.2)
    for lbl, col in zip(ax.get_xticklabels(), columns):
        if col["highlight"]:
            lbl.set_fontweight("bold")
    ax.set_yticks([i + 0.5 for i in range(nrow)])
    ax.set_yticklabels([f"{rows[k].label}\n要求 {rows[k].requirement}" if rows[k].requirement else rows[k].label
                        for k in row_keys], fontsize=8, color=text, linespacing=1.25)
    ax.tick_params(length=0, pad=3)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xlabel("")
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold", color=text, pad=30 if ncol else 6)
    handles = [Patch(facecolor=_cell_fill(theme, MetricCell("", "", "", "", s, "scored"), metric_min), label=l)
               for s, l in ((metric_min, f"≥{metric_min:.0f}"), (metric_min - 10, f"{metric_min - 20:.0f}~{metric_min:.0f}"),
                            (0.0, f"<{metric_min - 20:.0f}"))]
    leg = ax.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, -0.02), ncol=3, fontsize=7.5,
                    frameon=False, labelcolor=text, handlelength=1.2, columnspacing=1.2)
    leg.set_zorder(20)
    _finish(fig)


# ══════════════════════════════════════════════════════════════════════
# 图 3：参数调优变化量
# ══════════════════════════════════════════════════════════════════════

def _param_short(name: str) -> str:
    for prefix in ("MOTORAI_", "MOTOR_"):
        if name.upper().startswith(prefix):
            return name[len(prefix):]
    return name


def plot_param_delta(fig: Figure, theme: Any, deltas: list[ParameterDelta], subject: str,
                     basis_note: str, empty_message: str = "") -> None:
    title = f"参数调优变化量 · {subject}" if subject else "参数调优变化量"
    if empty_message:
        show_message(fig, theme, empty_message, title)
        return
    changed = [d for d in deltas if d.changed]
    unchanged = len(deltas) - len(changed)
    if not changed:
        msg = "本轮参数无变化" if deltas else "暂无参数数据"
        show_message(fig, theme, msg + (f"\n{basis_note}" if basis_note else ""), title)
        return
    ax = _prepare(fig, theme)
    text = _tok(theme, "text", "#1f2937")
    border = _tok(theme, "border", "#e2e8f0")
    dec, inc = _DIVERGING_DARK if _is_dark(theme) else _DIVERGING_LIGHT
    changed.sort(key=lambda d: d.pct if d.pct is not None else 0.0)
    values = [d.pct if d.pct is not None else 0.0 for d in changed]
    labels = [f"{_param_short(d.name)}\n{_fmt_num(d.base)} → {_fmt_num(d.final)}" for d in changed]
    ys = list(range(len(changed)))
    ax.barh(ys, values, color=[inc if v >= 0 else dec for v in values], height=0.56, alpha=0.9, zorder=3)
    span = max([abs(v) for v in values] + [1.0])
    for y, d, v in zip(ys, changed, values):
        txt = f"{d.pct:+.1f}%" if d.pct is not None else "初值为 0"
        ax.text(v + (0.02 * span if v >= 0 else -0.02 * span), y, txt, va="center",
                ha="left" if v >= 0 else "right", fontsize=8, color=text, zorder=4)
    lo = min(values + [0.0])
    hi = max(values + [0.0])
    pad = 0.28 * span
    ax.set_xlim(lo - (pad if lo < 0 else 0.04 * span), hi + (pad if hi > 0 else 0.04 * span))
    ax.set_yticks(ys)
    ax.set_yticklabels(labels, fontsize=8, color=text, linespacing=1.2)
    ax.set_ylim(-0.6, len(changed) - 0.4)
    ax.axvline(0, color=_tok(theme, "border_strong", "#94a3b8"), lw=1.0, zorder=2)
    ax.grid(True, axis="x", alpha=0.35, color=border, lw=0.8, zorder=0)
    ax.tick_params(axis="y", length=0)
    xlabel = "变化 (%)"
    if unchanged:
        xlabel += f"   另有 {unchanged} 个参数未变"
    ax.set_xlabel(xlabel, color=text, fontsize=9)
    _titles(ax, theme, title)
    _finish(fig)


# ══════════════════════════════════════════════════════════════════════
# 图 4：得分变化曲线
# ══════════════════════════════════════════════════════════════════════

def plot_score_trend(fig: Figure, theme: Any, candidates: list[CandidateRound], overall_min: float,
                     winner: str = "") -> None:
    """本轮全部方案的逐次总分；空心=参数已回退，×=失败/中断，★=最佳。"""
    title = "得分变化"
    archived = [c for c in candidates if not c.legacy]
    if not archived:
        msg = "旧版归档没有逐次迭代记录" if candidates else "本轮还没有方案"
        show_message(fig, theme, msg, title)
        return
    if not any(c.iterations for c in archived):
        show_message(fig, theme, "本轮还没有迭代记录", title)
        return
    ax = _prepare(fig, theme)
    surface = _tok(theme, "surface", "#ffffff")
    text = _tok(theme, "text", "#1f2937")
    muted = _tok(theme, "muted", "#64748b")
    border = _tok(theme, "border", "#e2e8f0")
    max_index = 1
    any_rolled = any_failed = False
    cand_handles = []
    for cand in archived:
        color = candidate_color(cand.candidate_id, theme)
        scored = [it for it in cand.iterations if it.scored]
        if scored:
            ax.plot([it.index for it in scored], [it.score for it in scored], color=color, lw=1.8, zorder=3)
        for it in cand.iterations:
            max_index = max(max_index, it.index)
            if it.scored:
                ax.plot([it.index], [it.score], marker="o", ms=7, mew=1.6, ls="none", zorder=5,
                        mec=color, mfc=surface if it.rolled_back else color)
                any_rolled |= it.rolled_back
            elif it.failed:
                ax.plot([it.index], [0], marker="x", ms=8, mew=2.0, color=color, ls="none", zorder=5,
                        clip_on=False)
                any_failed = True
        best = cand.best
        if best is not None:
            ax.plot([best.index], [best.score], marker="*", ms=15, color=color, mec=surface, mew=1.0,
                    ls="none", zorder=7)
        label = short_id(cand.candidate_id) + (f" · 最佳 {best.score:.1f}" if best else "")
        cand_handles.append(Line2D([], [], color=color, lw=1.8, marker="o", ms=6, label=label))
    ax.axhline(overall_min, color=muted, ls="--", lw=1.0, zorder=2)
    ax.set_ylim(0, 102)
    ax.set_xlim(0.6, max_index + 0.4)
    ax.set_xticks(list(range(1, max_index + 1)))
    ax.set_xlabel("迭代次数", color=text, fontsize=9)
    ax.set_ylabel("总分", color=text, fontsize=9)
    ax.grid(True, alpha=0.35, color=border, lw=0.8)
    _titles(ax, theme, title)
    extras = [Line2D([], [], marker="*", ms=11, ls="none", color=muted, mec=surface, label="最佳")]
    if any_rolled:
        extras.append(Line2D([], [], marker="o", ms=6, ls="none", mec=muted, mfc=surface, mew=1.4,
                             label="已回退"))
    if any_failed:
        extras.append(Line2D([], [], marker="x", ms=7, mew=1.8, ls="none", color=muted, label="失败/中断"))
    _legend(ax, theme, cand_handles + extras, loc="lower right")
    _finish(fig)
