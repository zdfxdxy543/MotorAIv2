"""Problem reports for the MotorAI UI.

The Optimize agent's stdout is read by Competition/competition_runner.py, which forwards

* ``[error] <stage>：<summary>`` and ``[warning] <stage>：<summary>`` as progress lines (shown in the
  "调试详情" panel and in the status line), and
* ``[detail] <text>`` as extra lines in the "调试详情" panel only.

Tool results that start with "Error:" otherwise only reach the language model, so a failed build,
controller or simulation was invisible in the UI.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional, Sequence

MAX_SUMMARY_CHARS = 200
MAX_DETAIL_LINES = 25
MAX_DETAIL_CHARS = 300

# Lines that carry the actual cause, in order of preference.
_CAUSE_PATTERNS = (
    re.compile(r'error\s+(C\d{4}|LNK\d{4}|MSB\d{4})', re.I),       # MSVC / linker / MSBuild
    re.compile(r'Cannot establish GMP SIL session|GMP SIL communication failed|frame header', re.I),
    re.compile(r'\[MotorAI\].*(fault|故障)', re.I),                   # controller-reported fault
    re.compile(r'Exception|Traceback|错误使用|仿真期间出现错误|error_msg|Error using', re.I),
    re.compile(r'timed out|timeout|超时', re.I),
    re.compile(r'returncode=|exit code|exited', re.I),
)
# Wrapper lines added by the orchestration itself; never the cause.
_WRAPPER = re.compile(r'^(Error: closed loop stopped|Error: closed-loop|\[[a-z_.]+\]$|OK:)', re.I)


def _clean(line: str) -> str:
    return re.sub(r'\s+', ' ', line).strip()


def _interesting_lines(text: str) -> list[str]:
    lines = [_clean(line) for line in (text or '').splitlines()]
    return [line for line in lines if line and not _WRAPPER.match(line)]


def summarize(text: str) -> str:
    """Pick the line that most likely states the cause."""
    lines = _interesting_lines(text)
    for pattern in _CAUSE_PATTERNS:
        for line in lines:
            if pattern.search(line):
                return line[:MAX_SUMMARY_CHARS]
    for line in lines:
        if line.lower().startswith('error'):
            return line[:MAX_SUMMARY_CHARS]
    return (lines[0] if lines else '(no message)')[:MAX_SUMMARY_CHARS]


def detail_lines(text: str, limit: int = MAX_DETAIL_LINES) -> list[str]:
    """Cause-like lines first, then the remaining text, without duplicates."""
    lines = _interesting_lines(text)
    picked: list[str] = []
    for pattern in _CAUSE_PATTERNS:
        for line in lines:
            if pattern.search(line) and line not in picked:
                picked.append(line)
    for line in lines:
        if line not in picked:
            picked.append(line)
    return [line[:MAX_DETAIL_CHARS] for line in picked[:limit]]


def report_problem(level: str, stage: str, text: str, *, summary: Optional[str] = None,
                   log_paths: Sequence[Optional[Path]] = (), detail: Optional[Iterable[str]] = None) -> None:
    """Print one problem report for the UI. ``level`` is 'error' or 'warning'."""
    tag = 'error' if level == 'error' else 'warning'
    print(f'[{tag}] {stage}：{summary or summarize(text)}', flush=True)
    for line in (detail if detail is not None else detail_lines(text)):
        print(f'[detail] {line}', flush=True)
    for path in log_paths:
        if path is not None:
            print(f'[detail] 日志：{path}', flush=True)
