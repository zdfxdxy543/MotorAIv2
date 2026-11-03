"""Which physical quantities a requirement text actually asks to be scored.

The metric-analysis model maps a requirement such as "转速 1000 rpm，调整时间 0.5 s，超调 3%" onto
combos like ``speed_overshoot``. It sometimes applies the same constraints to every quantity it is
offered (speed / torque / iq / id). The extra combos then receive the panel's built-in default targets
(3 A, 0.2 N·m) and thresholds sized for speed in rad/s, which have nothing to do with the project's
load and drag every score down. Only quantities named in the user's own text are kept.

Kept free of Qt so it can be tested without a display.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Iterable

# Controller-structure phrases name loops, not scored quantities: "在电流环与机械环控制器结构下" says
# nothing about scoring current. They are removed before looking for quantities.
_STRUCTURE_PATTERNS = (
    r'(?:电流|速度|转速|位置|机械|转矩|力矩)\s*(?:内|外)?\s*环',
    r'(?<![A-Za-z0-9])(?:current|speed|velocity|mech|mechanical|position|pos|torque)[_\s-]*(?:loop|ctrl)s?(?![A-Za-z0-9])',
)

_ASCII_LEFT = r'(?<![A-Za-z0-9_])'
_ASCII_RIGHT = r'(?![A-Za-z0-9_])'

_QUANTITY_PATTERNS: dict[str, tuple[str, ...]] = {
    'speed': (
        r'转速', r'速度', r'rpm', r'rad\s*/\s*s',
        _ASCII_LEFT + r'(?:speed|velocity)' + _ASCII_RIGHT,
    ),
    'torque': (
        r'转矩', r'扭矩', r'力矩', r'N\s*[·*.]?\s*m' + _ASCII_RIGHT,
        _ASCII_LEFT + r'torque' + _ASCII_RIGHT,
    ),
    'iq': (
        _ASCII_LEFT + r'i_?q' + _ASCII_RIGHT, r'q\s*轴\s*电流', r'交轴\s*电流', r'转矩\s*电流',
    ),
    'id': (
        _ASCII_LEFT + r'i_?d' + _ASCII_RIGHT, r'd\s*轴\s*电流', r'直轴\s*电流', r'励磁\s*电流',
    ),
}

# "电流超调不超过 10%" does not say which axis; leave that choice to the model.
_GENERIC_CURRENT_PATTERNS = (r'电流', _ASCII_LEFT + r'current' + _ASCII_RIGHT)

DEFAULT_SPEED_ITEMS = (
    {'combo': 'speed_overshoot', 'constraints': []},
    {'combo': 'speed_settling_time', 'constraints': []},
    {'combo': 'speed_steady_state_error', 'constraints': []},
)


def strip_structure_phrases(text: str) -> str:
    result = str(text or '')
    for pattern in _STRUCTURE_PATTERNS:
        result = re.sub(pattern, ' ', result, flags=re.IGNORECASE)
    return result


def mentioned_physical_quantities(*texts: str) -> set[str]:
    """Quantities ('speed', 'torque', 'iq', 'id') named in any of *texts*."""
    found: set[str] = set()
    for text in texts:
        cleaned = strip_structure_phrases(text)
        if not cleaned.strip():
            continue
        # Axis currents first, then remove them: "q轴电流" must not also count as a generic current
        # (which would add id), nor "转矩电流" as torque.
        for quantity in ('iq', 'id'):
            for pattern in _QUANTITY_PATTERNS[quantity]:
                if re.search(pattern, cleaned, flags=re.IGNORECASE):
                    found.add(quantity)
                    cleaned = re.sub(pattern, ' ', cleaned, flags=re.IGNORECASE)
        for quantity in ('speed', 'torque'):
            if any(re.search(p, cleaned, flags=re.IGNORECASE) for p in _QUANTITY_PATTERNS[quantity]):
                found.add(quantity)
        if any(re.search(p, cleaned, flags=re.IGNORECASE) for p in _GENERIC_CURRENT_PATTERNS):
            found.update(('iq', 'id'))
    return found


def item_quantity(item: Any) -> str:
    """'speed' for {'combo': 'speed_overshoot'} or 'speed_overshoot'; '' if not recognisable."""
    combo = item if isinstance(item, str) else (item.get('combo', '') if isinstance(item, dict) else '')
    parts = str(combo).split('_', 1)
    return parts[0].strip().lower() if len(parts) == 2 else ''


def item_combo(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get('combo', ''))
    return ''


def filter_metric_items(items: Iterable[Any], *texts: str) -> dict[str, Any]:
    """Keep only metric items whose quantity is named in *texts*.

    Returns {'items', 'dropped', 'mentioned', 'note'}:
    - nothing recognisable named in the text: items unchanged (cannot judge);
    - every item dropped although speed is named: the default speed overshoot / settling time /
      steady-state error items (the panel's existing fallback);
    - every item dropped and speed not named: items unchanged.
    """
    items = list(items or [])
    mentioned = mentioned_physical_quantities(*texts)
    if not mentioned:
        return {'items': items, 'dropped': [], 'mentioned': mentioned,
                'note': '需求文本中未识别到转速/转矩/电流，保留模型给出的全部指标'}
    kept = [item for item in items if item_quantity(item) in mentioned]
    dropped = [item for item in items if item_quantity(item) not in mentioned]
    note = ''
    if not kept:
        if 'speed' in mentioned:
            kept = [dict(item) for item in DEFAULT_SPEED_ITEMS]
            note = '模型给出的指标都不属于需求中提到的物理量，改用默认转速指标'
        else:
            kept, dropped = items, []
            note = '模型给出的指标都不属于需求中提到的物理量，保留原结果'
    return {'items': kept, 'dropped': dropped, 'mentioned': mentioned, 'note': note}


def metric_analysis_log_path(project_json: str | Path) -> Path:
    return Path(project_json).expanduser().resolve().parent / 'log' / 'ui' / 'metric_analysis.log'


def append_metric_analysis_log(project_json: str | Path, record: dict[str, Any]) -> Path:
    """Append one metric-analysis record (model replies, kept/dropped combos) to the project log."""
    path = metric_analysis_log_path(project_json)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"===== {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} 评价指标分析 ====="]
    for key in ('user_input', 'objective'):
        lines.append(f'{key}: {record.get(key, "")}')
    for index, reply in enumerate(record.get('replies') or [], start=1):
        lines.append(f'模型返回 #{index}: {reply}')
    for key in ('mentioned', 'kept', 'dropped', 'note', 'error'):
        value = record.get(key)
        if value in (None, '', [], set()):
            continue
        if isinstance(value, (set, list, tuple)):
            value = json.dumps(sorted(value) if isinstance(value, set) else list(value), ensure_ascii=False)
        lines.append(f'{key}: {value}')
    with path.open('a', encoding='utf-8') as handle:
        handle.write('\n'.join(lines) + '\n\n')
    return path
