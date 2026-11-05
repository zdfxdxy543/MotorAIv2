"""round_archive.py — 读取 rounds/round_NN 下的逐次迭代归档，供仿真图表使用。

不依赖 Qt，便于单元测试。目录约定见 docs/iteration-log-archives.md：

    rounds/round_NN/
    ├─ round_feedback.json              # 本轮结束后才有
    └─ candidates/candidate_XX/
       ├─ candidate_summary.json
       └─ iteration_NNN/
          ├─ iteration.json             # status / overall_score / parameters_rolled_back
          ├─ parameters.json            # 本次实际仿真的输入参数
          └─ log/
             ├─ evaluation_result.json
             ├─ build/run_exe.log       # [MotorAI] t=… ms: output enabled
             └─ simulation/processed.json

旧版工程（没有 iteration_NNN 目录）退化为每个 candidate 一条“最终”记录，
数据取自 candidate 目录下的 log/optimize/。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
from typing import Any


SPEED_SIGNAL = "rotor_speed_rad_s"

DEFAULT_OVERALL_SCORE_MIN = 85.0
DEFAULT_METRIC_SCORE_MIN = 80.0

SIGNAL_LABELS: dict[str, str] = {
    "rotor_speed_rad_s": "转速",
    "rotor_angle_rad": "转角",
    "electromagnetic_torque_nm": "转矩",
    "stator_iq_a": "iq",
    "stator_id_a": "id",
}

SIGNAL_UNITS: dict[str, str] = {
    "rotor_speed_rad_s": "rad/s",
    "rotor_angle_rad": "rad",
    "electromagnetic_torque_nm": "N·m",
    "stator_iq_a": "A",
    "stator_id_a": "A",
}

METRIC_LABELS: dict[str, str] = {
    "overshoot": "超调",
    "settling_time": "调整时间",
    "steady_state_error": "稳态误差",
    "rise_time": "上升时间",
    "ripple": "纹波",
    "peak_value": "峰值",
    "min_value": "最小值",
    "final_value": "终值",
    "peak_to_peak": "峰峰值",
    "mean_absolute_error": "平均绝对误差",
    "rms_error": "均方根误差",
    "zero_crossing_count": "过零次数",
    "linear_fit_r2": "线性度 R²",
    "response_delay": "响应延迟",
    "stability": "稳定性",
}

_ENABLE_RE = re.compile(r"\[MotorAI\]\s*t=(\d+)\s*ms:\s*output enabled")


# ══════════════════════════════════════════════════════════════════════
# 数据结构
# ══════════════════════════════════════════════════════════════════════

@dataclass
class IterationRecord:
    """一次仿真尝试（归档中的一个 iteration_NNN 目录）。"""

    index: int
    iteration_id: str
    status: str
    score: float | None
    rolled_back: bool
    folder: Path
    processed_path: Path | None
    evaluation_path: Path | None
    parameters: dict[str, float] = field(default_factory=dict)
    error: str = ""
    legacy: bool = False
    _evaluation: dict[str, Any] | None = field(default=None, repr=False)
    _enable_time: float | None | bool = field(default=False, repr=False)

    @property
    def label(self) -> str:
        return "最终" if self.legacy and self.iteration_id == "final" else f"第{self.index}次"

    @property
    def scored(self) -> bool:
        return self.status == "completed" and self.score is not None

    @property
    def failed(self) -> bool:
        return self.status in ("failed", "interrupted")

    @property
    def evaluation(self) -> dict[str, Any]:
        if self._evaluation is None:
            self._evaluation = read_json(self.evaluation_path) if self.evaluation_path else {}
        return self._evaluation

    @property
    def enable_time_s(self) -> float | None:
        """控制器输出使能时刻（s），取自 run_exe.log；没有记录时为 None。"""
        if self._enable_time is False:
            self._enable_time = _read_enable_time(self.folder / "log" / "build" / "run_exe.log")
        return self._enable_time  # type: ignore[return-value]

    def status_text(self) -> str:
        if self.scored:
            return f"{self.score:.1f}分"
        return {
            "failed": "失败",
            "interrupted": "中断",
            "running": "运行中",
        }.get(self.status, "无分数")


@dataclass
class CandidateRound:
    """某一轮中的一个 candidate。"""

    candidate_id: str
    folder: Path
    iterations: list[IterationRecord]
    legacy: bool = False

    @property
    def best(self) -> IterationRecord | None:
        """与 iteration_archive.update_summary 相同：成功评价中分数最高的一次（并列取最早）。"""
        scored = [it for it in self.iterations if it.scored and math.isfinite(it.score or 0.0)]
        return max(scored, key=lambda it: it.score) if scored else None

    @property
    def baseline(self) -> IterationRecord | None:
        """本轮第一次带输入参数的迭代，作为参数变化量的基准。"""
        for it in self.iterations:
            if it.parameters:
                return it
        return None


@dataclass
class MetricCell:
    key: str
    label: str
    requirement: str
    value_text: str
    score: float | None
    status: str  # scored / error / skipped / missing
    order: int = 0


@dataclass
class ParameterDelta:
    name: str
    base: float
    final: float
    pct: float | None  # 基准为 0 时为 None

    @property
    def changed(self) -> bool:
        if self.pct is None:
            return abs(self.final - self.base) > 1e-12
        return abs(self.pct) > 0.05


# ══════════════════════════════════════════════════════════════════════
# 基础读取
# ══════════════════════════════════════════════════════════════════════

def read_json(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _read_enable_time(path: Path) -> float | None:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read(512 * 1024)
    except OSError:
        return None
    m = _ENABLE_RE.search(text)
    return int(m.group(1)) / 1000.0 if m else None


def _numeric_parameters(data: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in data.items():
        num = _finite(value)
        if num is not None:
            out[str(key)] = num
    return out


def _round_dir(project_root: Path, round_number: int) -> Path:
    return Path(project_root) / "rounds" / f"round_{round_number:02d}"


def _iteration_dirs(candidate_dir: Path) -> list[Path]:
    return sorted(p for p in candidate_dir.glob("iteration_*")
                  if p.is_dir() and p.name.removeprefix("iteration_").isdigit())


# ══════════════════════════════════════════════════════════════════════
# 轮次与 candidate
# ══════════════════════════════════════════════════════════════════════

def list_rounds(project_root: Path) -> list[int]:
    """有数据可画的轮次（升序）：已写 round_feedback.json，或已有迭代归档。

    提前生成的下一轮策略目录（还没有任何 iteration_NNN）不列出。
    """
    rounds_dir = Path(project_root) / "rounds"
    if not rounds_dir.is_dir():
        return []
    result: list[int] = []
    for d in rounds_dir.glob("round_*"):
        num = d.name.removeprefix("round_")
        if not (d.is_dir() and num.isdigit()):
            continue
        has_feedback = (d / "round_feedback.json").is_file()
        has_iterations = any(_iteration_dirs(c) for c in (d / "candidates").glob("candidate_*") if c.is_dir())
        if has_feedback or has_iterations:
            result.append(int(num))
    return sorted(result)


def round_finished(project_root: Path, round_number: int) -> bool:
    return (_round_dir(project_root, round_number) / "round_feedback.json").is_file()


def round_feedback(project_root: Path, round_number: int) -> dict[str, Any]:
    return read_json(_round_dir(project_root, round_number) / "round_feedback.json")


def load_round(project_root: Path, round_number: int) -> list[CandidateRound]:
    """读取一轮中全部 candidate 的逐次记录。"""
    cand_root = _round_dir(project_root, round_number) / "candidates"
    cdirs = sorted(d for d in cand_root.glob("candidate_*") if d.is_dir()) if cand_root.is_dir() else []
    if not cdirs:
        # 旧版工程只在换轮时备份 rounds/round_NN，最后一轮的数据仍在工作区 candidates/。
        rounds = list_rounds(project_root)
        if not rounds or round_number != rounds[-1]:
            return []
        workspace = Path(project_root) / "candidates"
        legacy = [(d, _load_legacy_final(d)) for d in sorted(workspace.glob("candidate_*")) if d.is_dir()]
        return [CandidateRound(d.name, d, [rec], legacy=True) for d, rec in legacy if rec is not None]
    result: list[CandidateRound] = []
    for cdir in cdirs:
        dirs = _iteration_dirs(cdir)
        if dirs:
            result.append(CandidateRound(cdir.name, cdir, [_load_iteration(d) for d in dirs]))
        else:
            legacy = _load_legacy_final(cdir)
            result.append(CandidateRound(cdir.name, cdir, [legacy] if legacy else [],
                                         legacy=legacy is not None))
    return result


def _load_iteration(folder: Path) -> IterationRecord:
    record = read_json(folder / "iteration.json")
    num = folder.name.removeprefix("iteration_")
    processed = folder / "log" / "simulation" / "processed.json"
    evaluation = folder / "log" / "evaluation_result.json"
    status = str(record.get("status") or ("completed" if processed.is_file() else "running"))
    score = _finite(record.get("overall_score"))
    if score is None and status == "completed":
        score = _finite(read_json(evaluation).get("overall_score"))
    return IterationRecord(
        index=int(num),
        iteration_id=folder.name,
        status=status,
        score=score,
        rolled_back=bool(record.get("parameters_rolled_back")),
        folder=folder,
        processed_path=processed if processed.is_file() else None,
        evaluation_path=evaluation if evaluation.is_file() else None,
        parameters=_numeric_parameters(read_json(folder / "parameters.json")),
        error=str(record.get("error") or ""),
        legacy=bool(record.get("legacy_partial")),
    )


def _load_legacy_final(cdir: Path) -> IterationRecord | None:
    log = cdir / "log" / "optimize"
    processed = log / "simulation" / "processed.json"
    evaluation = log / "evaluation_result.json"
    if not processed.is_file() and not evaluation.is_file():
        return None
    final_eval = read_json(log / "tuning_result.json").get("final_evaluation")
    eval_data = final_eval if isinstance(final_eval, dict) and final_eval.get("metrics") else read_json(evaluation)
    score = _finite(eval_data.get("overall_score"))
    rec = IterationRecord(
        index=1, iteration_id="final", status="completed" if score is not None else "failed",
        score=score, rolled_back=False, folder=cdir,
        processed_path=processed if processed.is_file() else None,
        evaluation_path=evaluation if evaluation.is_file() else None,
        legacy=True,
    )
    rec._evaluation = eval_data
    rec._enable_time = None
    return rec


def winner_id(project_root: Path, round_number: int, candidates: list[CandidateRound]) -> str:
    """本轮胜出者：round_feedback 的 winner；本轮未结束时取当前最佳分最高者。"""
    winner = round_feedback(project_root, round_number).get("winner")
    if isinstance(winner, dict) and winner.get("candidate_id"):
        return str(winner["candidate_id"])
    best = [(c.best.score, c.candidate_id) for c in candidates if c.best is not None]
    return max(best)[1] if best else ""


def stop_thresholds(project_json: Path | None) -> tuple[float, float]:
    """(总分停止线, 单项最低分)，取自项目 JSON 的 stop_conditions。"""
    conds = read_json(project_json).get("stop_conditions") if project_json else None
    overall, metric = DEFAULT_OVERALL_SCORE_MIN, DEFAULT_METRIC_SCORE_MIN
    if isinstance(conds, dict):
        overall = _finite(conds.get("overall_score_min")) or overall
        metric = _finite(conds.get("metric_score_min")) or metric
    return overall, metric


def archive_signature(project_root: Path) -> tuple:
    """用于定时刷新：轮次反馈与每个 iteration.json / processed.json 的时间和大小。"""
    rounds_dir = Path(project_root) / "rounds"
    items: list[tuple] = []
    if not rounds_dir.is_dir():
        return ()
    patterns = (
        "round_*/round_feedback.json",
        "round_*/candidates/candidate_*/iteration_*/iteration.json",
        "round_*/candidates/candidate_*/iteration_*/log/simulation/processed.json",
    )
    for pattern in patterns:
        for p in rounds_dir.glob(pattern):
            try:
                st = p.stat()
            except OSError:
                continue
            items.append((str(p.relative_to(rounds_dir)), st.st_mtime_ns, st.st_size))
    return tuple(sorted(items))


# ══════════════════════════════════════════════════════════════════════
# 波形、指标、参数
# ══════════════════════════════════════════════════════════════════════

def load_signal(processed_path: Path | None, name: str = SPEED_SIGNAL) -> tuple[list[float], list[float]]:
    sig = read_json(processed_path).get("signals", {}).get(name, {}) if processed_path else {}
    if not isinstance(sig, dict):
        return [], []
    time, values = sig.get("time") or [], sig.get("values") or []
    n = min(len(time), len(values))
    return [float(t) for t in time[:n]], [float(v) for v in values[:n]]


def _metric_entries(evaluation: dict[str, Any]) -> dict[str, dict[str, Any]]:
    metrics = evaluation.get("metrics")
    if isinstance(metrics, dict):
        return {str(k): v for k, v in metrics.items() if isinstance(v, dict)}
    if isinstance(metrics, list):
        out = {}
        for i, m in enumerate(metrics):
            if isinstance(m, dict):
                key = str(m.get("extra", {}).get("result_name") or m.get("metric_name") or i)
                out[key] = m
        return out
    return {}


def _metric_kind(entry: dict[str, Any]) -> str:
    return str(entry.get("resolved_metric_name") or entry.get("metric_name") or "")


def _format_metric_value(entry: dict[str, Any], value: float, compact: bool = False) -> str:
    """compact=True 用于要求值（0.5 s、3 %），否则保留固定小数位便于逐次比较。"""
    kind = _metric_kind(entry)
    unit = str(entry.get("unit") or "")
    signal = str(entry.get("signal") or "")
    if kind == "overshoot":
        return f"{value * 100:.3g} %" if compact else f"{value * 100:.1f} %"
    if unit == "s":
        if compact:
            return f"{value:.3g} s"
        return f"{value:.3f} s" if abs(value) < 10 else f"{value:.1f} s"
    if unit == "count":
        return f"{value:.0f}"
    if unit == "ratio":
        return f"{value:.3g}" if compact else f"{value:.3f}"
    phys = SIGNAL_UNITS.get(signal, "")
    text = f"{value:.3g}" if abs(value) < 100 else f"{value:.1f}"
    return f"{text} {phys}".strip()


def metric_label(entry: dict[str, Any]) -> str:
    signal = SIGNAL_LABELS.get(str(entry.get("signal") or ""), str(entry.get("signal") or ""))
    kind = _metric_kind(entry)
    return f"{signal}{METRIC_LABELS.get(kind, kind)}"


def metric_requirement(entry: dict[str, Any]) -> str:
    good = _finite((entry.get("extra") or {}).get("good_threshold"))
    if good is None:
        return ""
    op = "≥" if str(entry.get("optimization_direction") or "minimize") == "maximize" else "≤"
    return f"{op} {_format_metric_value(entry, good, compact=True)}"


def metric_cells(evaluation: dict[str, Any]) -> dict[str, MetricCell]:
    cells: dict[str, MetricCell] = {}
    for order, (key, entry) in enumerate(_metric_entries(evaluation).items()):
        value = _finite(entry.get("value"))
        score = _finite(entry.get("score"))
        status = str(entry.get("score_status") or ("scored" if score is not None else "error"))
        if str(entry.get("status") or "ok") != "ok" or value is None:
            status = "error"
        idx = entry.get("metric_index")
        cells[key] = MetricCell(
            key=key,
            label=metric_label(entry),
            requirement=metric_requirement(entry),
            value_text=_format_metric_value(entry, value) if value is not None else "报错",
            score=score if status == "scored" else None,
            status=status,
            order=int(idx) if isinstance(idx, int) else order,
        )
    return cells


def settling_info(evaluation: dict[str, Any], signal: str = SPEED_SIGNAL) -> tuple[float | None, float | None, float | None]:
    """(调整时间 s, 容差比例, 目标值)，取自评价结果中该信号的 settling_time 指标。"""
    settle, tol, target = None, None, None
    for entry in _metric_entries(evaluation).values():
        if str(entry.get("signal") or "") != signal:
            continue
        if target is None:
            target = _finite(entry.get("target_value"))
        if _metric_kind(entry) == "settling_time":
            if str(entry.get("status") or "ok") == "ok":
                settle = _finite(entry.get("value"))
            tol = _finite((entry.get("extra") or {}).get("tolerance_ratio"))
    return settle, tol, target


def parameter_deltas(candidate: CandidateRound) -> tuple[list[ParameterDelta], IterationRecord | None, IterationRecord | None]:
    """本轮第一次输入参数 → 本轮最佳那次的输入参数。"""
    base, best = candidate.baseline, candidate.best
    if base is None or best is None or not best.parameters:
        return [], base, best
    deltas: list[ParameterDelta] = []
    for name, final in best.parameters.items():
        start = base.parameters.get(name)
        if start is None:
            continue
        pct = (final - start) / abs(start) * 100.0 if abs(start) > 1e-12 else None
        deltas.append(ParameterDelta(name, start, final, pct))
    return deltas, base, best


def legacy_parameter_deltas(project_root: Path, round_number: int, candidate_id: str) -> list[ParameterDelta]:
    """旧版工程：round_feedback 中的 final_parameters（基准为生成时初值）。"""
    for c in round_feedback(project_root, round_number).get("candidates", []):
        if isinstance(c, dict) and str(c.get("candidate_id")) == candidate_id:
            out = []
            for p in c.get("final_parameters", []) or []:
                if not isinstance(p, dict):
                    continue
                start, final = _finite(p.get("initial_value")), _finite(p.get("final_value"))
                if start is None or final is None:
                    continue
                pct = _finite(p.get("delta_pct"))
                out.append(ParameterDelta(str(p.get("name")), start, final,
                                          pct if abs(start) > 1e-12 else None))
            return out
    return []
