"""chat_record.py — 项目对话记录（<项目>/record.json）的读写，不依赖 Qt。

record.json 结构不变：{"main_program": [...], "requirement": [...]}。main_program 中的条目：

    {"role": "user" | "assistant", "text": ..., "timestamp": ...}          文字消息
    {"kind": "intent_confirm", ...}                                       意图确认卡片（原有）
    {"role": "debug", "kind": "debug", "debug_file": "log/ui/chat_debug/xxx.log",
     "first_line": ..., "timestamp": ...}                                 调试详情（一个气泡一条）
    {"kind": "load_curve", "points": [[转速, 转矩], ...] | null, "saved_at": ..., "timestamp": ...}
                                                                          负载曲线卡片（保存时记下当时的点）
    {"kind": "tuning_confirm", "status": "pending" | "confirmed" | "cancelled", "timestamp": ...}
                                                                          启动调优确认卡片

调试详情正文按气泡写在 log/ui/chat_debug/ 下的独立文件里，新行直接追加到文件，
不重写 record.json；重新打开项目时气泡默认收起，展开才读文件。
record.json 写入用临时文件 + 替换，避免写到一半时程序退出把文件写坏。
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from typing import Any

RECORD_FILE = "record.json"
DEBUG_DIR = Path("log") / "ui" / "chat_debug"
DEBUG_DISPLAY_LIMIT = 256 * 1024  # 展开时最多显示的字节数（取末尾）


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def record_path(project_folder: Path) -> Path:
    return Path(project_folder) / RECORD_FILE


def read_record(project_folder: Path) -> dict[str, Any]:
    try:
        data = json.loads(record_path(project_folder).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def write_record_key(project_folder: Path, key: str, value: Any) -> None:
    """只替换 record.json 中的一个键（main_program / requirement），其余键保留。"""
    path = record_path(project_folder)
    data = read_record(project_folder) if path.exists() else {}
    data[key] = value
    _atomic_write_json(path, data)


def entries(project_folder: Path, key: str = "main_program") -> list[Any]:
    value = read_record(project_folder).get(key)
    return value if isinstance(value, list) else []


def append_entry(project_folder: Path, entry: dict[str, Any], key: str = "main_program") -> None:
    history = entries(project_folder, key)
    history.append(entry)
    write_record_key(project_folder, key, history)


# ── 调试详情 ───────────────────────────────────────────────────────────

def is_debug_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("kind") == "debug" and bool(entry.get("debug_file"))


def _debug_file(project_folder: Path, entry: dict[str, Any]) -> Path:
    rel = Path(str(entry.get("debug_file") or ""))
    return rel if rel.is_absolute() else Path(project_folder) / rel


def _write_debug(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write((text or "").replace("\r\n", "\n") + "\n")


def new_debug_entry(project_folder: Path, text: str) -> dict[str, Any]:
    """新建一个调试详情气泡的记录，并把第一段内容写进它的文件。"""
    folder = Path(project_folder) / DEBUG_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    name, n = f"{stamp}.log", 1
    while (folder / name).exists():
        n += 1
        name = f"{stamp}_{n}.log"
    path = folder / name
    _write_debug(path, text)
    first = next((line.strip() for line in (text or "").splitlines() if line.strip()), "")
    return {
        "role": "debug",
        "kind": "debug",
        "debug_file": (DEBUG_DIR / name).as_posix(),
        "first_line": first[:160],
        "timestamp": now_iso(),
    }


def append_debug_text(project_folder: Path, entry: dict[str, Any], text: str) -> None:
    _write_debug(_debug_file(project_folder, entry), text)


def read_debug_text(project_folder: Path, entry: dict[str, Any], limit: int = DEBUG_DISPLAY_LIMIT) -> str:
    path = _debug_file(project_folder, entry)
    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            if size > limit:
                fh.seek(size - limit)
                data = fh.read()
                data = data[data.find(b"\n") + 1:] if b"\n" in data else data
                head = f"（内容较长，只显示最后 {limit // 1024} KB；完整内容见 {path}）\n"
                return head + data.decode("utf-8", errors="replace").rstrip("\n")
            return fh.read().decode("utf-8", errors="replace").rstrip("\n")
    except OSError:
        return f"（调试详情文件不存在：{path}）"


def append_debug_for_project(project_folder: Path, text: str) -> None:
    """给未打开的项目追加调试内容：接在最后一个调试气泡后面，否则新建一个。"""
    history = entries(project_folder)
    if history and is_debug_entry(history[-1]):
        append_debug_text(project_folder, history[-1], text)
        return
    history.append(new_debug_entry(project_folder, text))
    write_record_key(project_folder, "main_program", history)


# ── 卡片 ───────────────────────────────────────────────────────────────

def load_curve_entry() -> dict[str, Any]:
    return {"kind": "load_curve", "points": None, "timestamp": now_iso()}


def set_load_curve_points(entry: dict[str, Any], points) -> None:
    entry["points"] = [[float(x), float(y)] for x, y in points]
    entry["saved_at"] = now_iso()


def load_curve_points(entry: dict[str, Any]) -> list[tuple[float, float]]:
    out = []
    for item in entry.get("points") or []:
        try:
            x, y = item
            out.append((float(x), float(y)))
        except (TypeError, ValueError):
            continue
    return out


def tuning_confirm_entry() -> dict[str, Any]:
    return {"kind": "tuning_confirm", "status": "pending", "timestamp": now_iso()}
