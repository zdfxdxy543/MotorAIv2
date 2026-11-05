"""result_summary.py — 由评价数据直接生成“调优结果”面板的中文结果摘要（不依赖 Qt、不调用大模型）。

内容：总分与停止条件是否满足、各单项及未达标项、最佳出现在第几轮第几次、最终参数。
数据来自 rounds/ 下的逐次迭代归档（core/round_archive.py）；旧版工程退化为每轮每方案一条“最终”记录。

另提供 Agent 分析原文的读取和译文缓存（<项目>/log/ui/agent_analysis_zh.json，按原文 SHA-256 索引）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
from typing import Any

from core import round_archive as ra

TRANSLATION_CACHE = Path("log") / "ui" / "agent_analysis_zh.json"


# ══════════════════════════════════════════════════════════════════════
# 数据结构
# ══════════════════════════════════════════════════════════════════════

@dataclass
class ConditionCheck:
    label: str
    ok: bool
    actual: str


@dataclass
class MetricLine:
    label: str
    value_text: str
    requirement: str
    score: float | None
    ok: bool
    gap: str = ""
    status: str = "scored"


@dataclass
class BestLocation:
    round_number: int
    candidate: ra.CandidateRound
    iteration: ra.IterationRecord

    @property
    def legacy(self) -> bool:
        return self.candidate.legacy


@dataclass
class ResultSummary:
    score: float
    overall_min: float
    metric_min: float
    checks: list[ConditionCheck]
    all_met: bool | None  # None：项目没有设置停止条件
    metrics: list[MetricLine]
    best: BestLocation | None
    rounds: list[int]
    parameters: list[tuple[str, float]] = field(default_factory=list)
    unfinished_round: int | None = None

    @property
    def failed_metrics(self) -> list[MetricLine]:
        return [m for m in self.metrics if not m.ok]

    @property
    def location_text(self) -> str:
        b = self.best
        if b is None:
            return ""
        if b.legacy:
            where = f"第 {b.round_number} 轮 · {b.candidate.candidate_id}（旧版归档，无逐次记录）"
        else:
            total = len(b.candidate.iterations)
            where = f"第 {b.round_number} 轮 · {b.candidate.candidate_id} · 第 {b.iteration.index} 次迭代（该方案本轮共 {total} 次）"
        return where


# ══════════════════════════════════════════════════════════════════════
# 停止条件（与 Optimize/agent_core/app.py 和 competition_runner.stop_conditions_met 一致）
# ══════════════════════════════════════════════════════════════════════

def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
    value = float(value)
    return value if math.isfinite(value) else None


def _fmt_score(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-6:
        return f"{round(value):.0f}"
    return f"{math.floor(value * 10) / 10:.1f}"


def _lowest_metric_label(evaluation: dict[str, Any]) -> str:
    cells = [c for c in ra.metric_cells(evaluation).values() if c.score is not None]
    return min(cells, key=lambda c: c.score).label if cells else ""


def stop_condition_checks(evaluation: dict[str, Any], conditions: dict[str, Any]) -> tuple[list[ConditionCheck], bool]:
    checks: list[ConditionCheck] = []
    if not isinstance(conditions, dict) or not conditions:
        return checks, False
    if "overall_score_min" in conditions:
        need, got = _num(conditions["overall_score_min"]), _num(evaluation.get("overall_score"))
        checks.append(ConditionCheck(f"总分 ≥ {_fmt_score(need)}", need is not None and got is not None and got >= need,
                                     _fmt_score(got)))
    err_key = "metric_error_count_max" if "metric_error_count_max" in conditions else (
        "max_metric_error_count" if "max_metric_error_count" in conditions else None)
    if err_key:
        need, got = _num(conditions[err_key]), _num(evaluation.get("metric_error_count"))
        checks.append(ConditionCheck(f"评价报错项 ≤ {_fmt_score(need)}",
                                     need is not None and got is not None and got <= need, _fmt_score(got)))
    if "metric_ok_count_min" in conditions:
        need, got = _num(conditions["metric_ok_count_min"]), _num(evaluation.get("metric_ok_count"))
        checks.append(ConditionCheck(f"有效指标数 ≥ {_fmt_score(need)}",
                                     need is not None and got is not None and got >= need, _fmt_score(got)))
    if "status_equals" in conditions:
        need, got = str(conditions["status_equals"]), str(evaluation.get("status"))
        checks.append(ConditionCheck(f"评价状态 = {need}", got == need, got))
    if "metric_score_min" in conditions:
        need, got = _num(conditions["metric_score_min"]), _num(evaluation.get("min_metric_score"))
        actual = _fmt_score(got)
        lowest = _lowest_metric_label(evaluation)
        if lowest and got is not None:
            actual += f"（{lowest}）"
        checks.append(ConditionCheck(f"单项最低分 ≥ {_fmt_score(need)}",
                                     need is not None and got is not None and got >= need, actual))
    return checks, bool(checks) and all(c.ok for c in checks)


# ══════════════════════════════════════════════════════════════════════
# 单项指标
# ══════════════════════════════════════════════════════════════════════

def _gap_text(entry: dict[str, Any]) -> str:
    """实测值超出要求值多少（只对 minimize 指标给出）。"""
    value = _num(entry.get("value"))
    good = _num((entry.get("extra") or {}).get("good_threshold"))
    if value is None or good is None:
        return ""
    direction = str(entry.get("optimization_direction") or "minimize")
    diff = value - good if direction != "maximize" else good - value
    if diff <= 0:
        return ""
    kind = str(entry.get("resolved_metric_name") or entry.get("metric_name") or "")
    if kind == "overshoot":
        return f"超出 {diff * 100:.1f} 个百分点"
    return f"超出 {ra._format_metric_value(entry, diff)}"


def metric_lines(evaluation: dict[str, Any], metric_min: float) -> list[MetricLine]:
    entries = ra._metric_entries(evaluation)
    cells = ra.metric_cells(evaluation)
    lines = []
    for key, cell in sorted(cells.items(), key=lambda kv: kv[1].order):
        ok = cell.score is not None and cell.score >= metric_min
        lines.append(MetricLine(cell.label, cell.value_text, cell.requirement, cell.score, ok,
                                _gap_text(entries.get(key, {})) if not ok else "", cell.status))
    return lines


# ══════════════════════════════════════════════════════════════════════
# 全局最佳与摘要
# ══════════════════════════════════════════════════════════════════════

def find_global_best(project_root: Path) -> tuple[BestLocation | None, list[int]]:
    """所有轮次中分数最高的一次成功评价（并列取更早的轮次、更早的迭代）。"""
    rounds = ra.list_rounds(project_root)
    best: BestLocation | None = None
    for rn in rounds:
        for cand in ra.load_round(project_root, rn):
            it = cand.best
            if it is None:
                continue
            if best is None or (it.score or 0.0) > (best.iteration.score or 0.0):
                best = BestLocation(rn, cand, it)
    return best, rounds


def _final_parameters(project_root: Path, best: BestLocation) -> list[tuple[str, float]]:
    if best.legacy:
        deltas = ra.legacy_parameter_deltas(project_root, best.round_number, best.candidate.candidate_id)
        return [(d.name, d.final) for d in deltas]
    return list(best.iteration.parameters.items())


def build_summary(project_root: Path, project_json: Path | None) -> ResultSummary | None:
    best, rounds = find_global_best(project_root)
    if best is None:
        return None
    conditions = ra.read_json(project_json).get("stop_conditions") if project_json else None
    if not isinstance(conditions, dict) or not conditions:
        conditions = ra.round_feedback(project_root, best.round_number).get("stop_conditions") or {}
    overall_min, metric_min = ra.stop_thresholds(project_json)
    if "metric_score_min" in conditions:
        metric_min = _num(conditions["metric_score_min"]) or metric_min
    evaluation = best.iteration.evaluation
    checks, all_met = stop_condition_checks(evaluation, conditions)
    unfinished = rounds[-1] if rounds and not ra.round_finished(project_root, rounds[-1]) else None
    return ResultSummary(
        score=float(best.iteration.score or 0.0),
        overall_min=overall_min,
        metric_min=metric_min,
        checks=checks,
        all_met=all_met if checks else None,
        metrics=metric_lines(evaluation, metric_min),
        best=best,
        rounds=rounds,
        parameters=_final_parameters(project_root, best),
        unfinished_round=unfinished,
    )


def build_summary_from_evaluation(evaluation: dict[str, Any], project_json: Path | None,
                                  parameters: dict[str, Any] | None = None) -> ResultSummary | None:
    """没有逐次归档时（非竞赛模式或早期工程）：只用 tuning_result.json 的 final_evaluation。"""
    score = _num(evaluation.get("overall_score"))
    if score is None:
        return None
    conditions = ra.read_json(project_json).get("stop_conditions") if project_json else None
    conditions = conditions if isinstance(conditions, dict) else {}
    overall_min, metric_min = ra.stop_thresholds(project_json)
    checks, all_met = stop_condition_checks(evaluation, conditions)
    params = [(str(k), float(v)) for k, v in (parameters or {}).items() if _num(v) is not None]
    return ResultSummary(score=score, overall_min=overall_min, metric_min=metric_min, checks=checks,
                         all_met=all_met if checks else None, metrics=metric_lines(evaluation, metric_min), best=None,
                         rounds=[], parameters=params)


def _fmt_param(value: float) -> str:
    if value == 0:
        return "0"
    if abs(value) >= 1000 or abs(value) < 1e-3:
        return f"{value:.4g}"
    return f"{value:.6g}"


def summary_html(summary: ResultSummary, colors: dict[str, str]) -> str:
    """生成给 QLabel 的富文本。colors 需要 text / muted / good / bad 四个键。"""
    esc = html.escape
    good, bad, muted, text = colors["good"], colors["bad"], colors["muted"], colors["text"]

    def mark(ok: bool) -> str:
        return f'<span style="color:{good};font-weight:600">✓</span>' if ok else \
            f'<span style="color:{bad};font-weight:600">✗</span>'

    parts: list[str] = []
    if summary.all_met is None:
        verdict = f'<span style="color:{muted}">项目未设置停止条件</span>'
    else:
        verdict = mark(summary.all_met) + " " + esc("已满足全部停止条件" if summary.all_met else "未满足全部停止条件")
    parts.append(
        f'<p style="margin:0 0 6px 0"><b>总分 {_fmt_score(summary.score)}</b>'
        f'<span style="color:{muted}"> / 100</span>　{verdict}</p>')
    if summary.checks:
        rows = "".join(
            f'<tr><td style="padding:1px 6px 1px 0">{mark(c.ok)}</td><td style="padding:1px 10px 1px 0">{esc(c.label)}</td>'
            f'<td style="color:{muted}">实际 {esc(c.actual)}</td></tr>' for c in summary.checks)
        parts.append(f'<table cellspacing="0" style="margin:0 0 8px 0">{rows}</table>')

    if summary.metrics:
        parts.append(f'<p style="margin:4px 0 2px 0"><b>各单项</b>'
                     f'<span style="color:{muted}">（单项 ≥ {_fmt_score(summary.metric_min)} 分为达标）</span></p>')
        rows = []
        for m in summary.metrics:
            req = f'要求 {esc(m.requirement)}' if m.requirement else ""
            score = f'{_fmt_score(m.score)} 分' if m.score is not None else ("报错" if m.status == "error" else "未计分")
            gap = f'<span style="color:{bad}">　{esc(m.gap)}</span>' if m.gap else ""
            rows.append(
                f'<tr><td style="padding:1px 6px 1px 0">{mark(m.ok)}</td>'
                f'<td style="padding:1px 10px 1px 0">{esc(m.label)}</td>'
                f'<td style="padding:1px 10px 1px 0">{esc(m.value_text)}</td>'
                f'<td style="padding:1px 10px 1px 0;color:{muted}">{req}</td>'
                f'<td style="padding:1px 0">{score}{gap}</td></tr>')
        parts.append(f'<table cellspacing="0" style="margin:0 0 6px 0">{"".join(rows)}</table>')
        failed = summary.failed_metrics
        if failed:
            names = "、".join(esc(m.label) for m in failed)
            parts.append(f'<p style="margin:0 0 8px 0;color:{bad}">未达标：{names}</p>')
        else:
            parts.append(f'<p style="margin:0 0 8px 0;color:{good}">各单项均已达标</p>')

    if summary.location_text:
        parts.append(f'<p style="margin:4px 0 2px 0"><b>最佳出现在</b>　{esc(summary.location_text)}</p>')
    span = f"共 {len(summary.rounds)} 轮" if summary.rounds else ""
    if summary.unfinished_round is not None:
        span += f"，第 {summary.unfinished_round} 轮尚未结束，结果可能还会变化"
    if span:
        parts.append(f'<p style="margin:0 0 8px 0;color:{muted}">{esc(span)}</p>')

    if summary.parameters:
        cells = [f'<td style="padding:1px 4px 1px 0;color:{muted}">{esc(n)}</td>'
                 f'<td style="padding:1px 16px 1px 0;color:{text}">{esc(_fmt_param(v))}</td>'
                 for n, v in summary.parameters]
        rows = "".join("<tr>" + "".join(cells[i:i + 2]) + "</tr>" for i in range(0, len(cells), 2))
        parts.append(f'<p style="margin:4px 0 2px 0"><b>最终参数</b></p>'
                     f'<table cellspacing="0">{rows}</table>')
    return "".join(parts)


# ══════════════════════════════════════════════════════════════════════
# Agent 分析：原文与译文缓存
# ══════════════════════════════════════════════════════════════════════

def _normalize(summary: Any) -> str:
    if summary is None:
        return ""
    if isinstance(summary, str):
        return summary.strip()
    if isinstance(summary, (list, tuple)):
        return "\n".join(s.strip() if isinstance(s, str) else json.dumps(s, ensure_ascii=False, indent=2)
                         for s in summary if s).strip()
    if isinstance(summary, dict):
        return json.dumps(summary, ensure_ascii=False, indent=2).strip()
    return str(summary).strip()


def agent_analysis_from_payload(payload: dict[str, Any]) -> str:
    """tuning_result.json 中调优 Agent 最后一次发言（assistant_summary），没有时用 setup_summary。"""
    if not isinstance(payload, dict):
        return ""
    for item in reversed(payload.get("rounds") or []):
        if isinstance(item, dict):
            text = _normalize(item.get("assistant_summary"))
            if text:
                return text
    return _normalize(payload.get("setup_summary"))


def best_tuning_result_path(best: BestLocation) -> Path | None:
    folder = best.candidate.folder
    for path in (folder / "tuning_result.json", folder / "log" / "optimize" / "tuning_result.json"):
        if path.is_file():
            return path
    return None


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cache_path(project_root: Path) -> Path:
    return Path(project_root) / TRANSLATION_CACHE


def cached_translation(project_root: Path, original: str) -> dict[str, Any] | None:
    entry = ra.read_json(_cache_path(project_root)).get(text_digest(original))
    return entry if isinstance(entry, dict) and isinstance(entry.get("text"), str) and entry["text"].strip() else None


def save_translation(project_root: Path, original: str, translated: str, model: str) -> None:
    path = _cache_path(project_root)
    data = ra.read_json(path)
    data[text_digest(original)] = {
        "text": translated.strip(),
        "model": model,
        "translated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


TRANSLATION_SYSTEM_PROMPT = (
    "你是电机控制领域的技术译者。把用户给出的英文调参分析译成通顺、地道的中文技术说明，"
    "读者是做电机控制的工程师。要求：\n"
    "1. 意译为主，按中文习惯重组句子，不要逐词直译；语气平实，像工程师写的调试记录。\n"
    "2. 用规范术语：overshoot→超调，settling time→调整时间，steady-state error→稳态误差，"
    "rise time→上升时间，bandwidth→带宽，observer→观测器，rollback→回退，iteration→迭代。\n"
    "3. 参数名、宏名、文件名、字段名（如 VEL_KP、SPEED_SLOPE_LIMIT、overall_score）、数值和单位保持原样。\n"
    "4. 保留 Markdown 结构（标题、列表、加粗、代码标记），不增删内容，不加评论。\n"
    "只输出译文。"
)
