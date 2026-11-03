"""Pure LLM-driven loop-id selector for controller design.

This script asks the LLM to select only the control loops needed by the
natural-language requirement and returns loop ids only. It does not generate
full architecture, topology, edges, or detailed block structure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None

MOTORAI_ROOT = Path(__file__).resolve().parents[1]
if str(MOTORAI_ROOT) not in sys.path:
    sys.path.insert(0, str(MOTORAI_ROOT))

from motorai_config import get_llm_settings, load_settings

DEFAULT_SETTINGS = {
    "api_key": "",
    "base_url": "https://api.siliconflow.cn/v1",
    "model": "deepseek-ai/DeepSeek-V3.2",
    "temperature": 0.0,
    "timeout": 180,
    "system_prompts": {
        "loop_selector": (
            "You are an expert control-loop selector. "
            "Given a natural-language controller requirement, output only the selected control loops and stable ids. "
            "Do not output full architecture. Return strict JSON only."
        )
    },
}


CANONICAL_LOOP_IDS = {
    "mech_loop": "loop_mech_001",
    "position_error_loop": "loop_position_error_001",
    "position_loop": "loop_position_001",
    "speed_loop": "loop_speed_001",
    "speed_error_loop": "loop_speed_error_001",
    "torque_loop": "loop_torque_001",
    "torque_reference_loop": "loop_torque_reference_001",
    "current_loop": "loop_current_001",
    "voltage_loop": "loop_voltage_001",
    "power_loop": "loop_power_001",
}


LOOP_ORDER_RANK = {
    "current_loop": 0,
    "voltage_loop": 1,
    "torque_loop": 2,
    "mech_loop": 3,
    "speed_loop": 3,
    "position_loop": 4,
    "power_loop": 5,
    "position_error_loop": 0,
    "speed_error_loop": 1,
    "torque_reference_loop": 2,
}


LOOP_PROPERTY_LIBRARY = {
    "position_error_loop": ["position_error"],
    "position_loop": ["position"],
    "speed_error_loop": ["speed_error"],
    "speed_loop": ["speed"],
    "torque_loop": ["torque_reference"],
    "torque_reference_loop": ["torque_reference"],
    "current_loop": ["real_speed"],
    "voltage_loop": ["voltage_reference"],
    "power_loop": ["power_reference"],
}

MECH_TARGETS = {"speed", "position"}
# Mechanical-loop methods the template merge (merge_loop_ids_into_ctl_main.py) can generate.
# "mit" (GMP mit_mech_ctrl.h) is not implemented in the templates yet: offering it produced C code that
# references an undeclared controller, so it is not offered and is mapped to pid.
MECH_METHODS = {"pid", "smc", "ladrc"}
UNSUPPORTED_MECH_METHODS = {"mit"}


def default_settings_path() -> Path:
    return MOTORAI_ROOT / "motorai_settings.json"


def read_llm_settings(path: str | Path | None = None) -> dict[str, Any]:
    config_path = Path(path or default_settings_path())

    loaded: dict[str, Any] = {}
    if config_path.exists():
        with open(config_path, "r", encoding="utf-8-sig") as handle:
            raw_loaded = json.load(handle)
        if isinstance(raw_loaded, dict):
            loaded = raw_loaded

    merged = dict(DEFAULT_SETTINGS)
    if "llm" in loaded:
        merged.update(get_llm_settings(load_settings(config_path)))
    else:
        # Backward-compatible flat settings support for explicit --llm-config users.
        merged.update({key: value for key, value in loaded.items() if key in {"api_key", "base_url", "model", "temperature", "timeout"}})

    prompts = dict(DEFAULT_SETTINGS.get("system_prompts") or {})
    prompts.update(loaded.get("system_prompts") or {})
    merged["system_prompts"] = prompts
    return merged


def resolve_api_key(settings: dict[str, Any]) -> str:
    settings_api_key = str(settings.get("api_key", "") or "").strip()

    def read_scope(name: str, scope: str) -> str:
        if scope == "process":
            return os.getenv(name, "").strip()

        if winreg is None:
            return ""

        try:
            root = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
            subkey = r"Environment" if scope == "user" else r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, name)
                return str(value).strip()
        except OSError:
            return ""

    return (
        settings_api_key
        or read_scope("SILICONFLOW_API_KEY", "process")
        or read_scope("SILICONFLOW_API_KEY", "user")
        or read_scope("SILICONFLOW_API_KEY", "machine")
        or read_scope("OPENAI_API_KEY", "process")
        or read_scope("OPENAI_API_KEY", "user")
        or read_scope("OPENAI_API_KEY", "machine")
    )


def strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z0-9_\-]*\n", "", cleaned)
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
    return cleaned.strip()


def call_chat(api_key: str, base_url: str, model: str, system_prompt: str, user_prompt: str, temperature: float, timeout: int) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    data = json.dumps(payload).encode("utf-8")

    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"HTTPError {error.code}: {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"URLError: {error}") from error


def extract_text(response_json: dict[str, Any]) -> str:
    choices = response_json.get("choices") or []
    if not choices:
        return ""
    message = choices[0].get("message") or {}
    return message.get("content") or ""


def build_user_prompt(requirement: str) -> str:
    return (
        "Task: Select controller loops and return a nested controller-structure summary.\n"
        "Hard constraints:\n"
        "1) Return STRICT JSON object only, no markdown, no prose.\n"
        "2) Return only the selected loops, not the full architecture.\n"
        "3) Use English for loop names.\n"
        "4) The root keys must be exactly: requirement, language, selected_loops.\n"
        "5) selected_loops must be a non-empty array.\n"
        "6) Each item in selected_loops must contain exactly: id, name, properties.\n"
        "7) id format must be: loop_XXX (example: loop_speed_001).\n"
        "8) Use only controller loops, such as position_error_loop, position_loop, speed_loop, speed_error_loop, torque_loop, torque_reference_loop, current_loop, voltage_loop, power_loop.\n"
        "9) Keep the set minimal but practical for the requirement.\n"
        "10) For motor speed control scenarios, prefer speed_loop + current_loop unless the requirement clearly asks for more loops.\n"
        "11) For position control scenarios, it is valid to return position_error_loop and torque_reference_loop when the requirement describes error-to-torque control.\n\n"
        "12) selected_loops must be ordered from inner loop to outer loop.\n"
        "13) properties must be a non-empty array of strings that names the key signals or variables used by that loop.\n"
        "14) For mech_loop (or speed/position mechanical loops that will be normalized to mech_loop), properties must contain exactly two items in order: [speed|position, pid|smc|ladrc]. SMC is position-only — always pair smc with position, never with speed.\n"
        "15) For non-mechanical loops, each loop must have exactly one property, and for known loop names it must come from the designed property library.\n"
        f"Natural-language requirement:\n{requirement.strip()}\n\n"
        "Output JSON template:\n"
        "{\"requirement\":\"...\",\"language\":\"en\",\"selected_loops\":[{\"id\":\"loop_current_001\",\"name\":\"current_loop\",\"properties\":[\"real_speed\"]},{\"id\":\"loop_mech_001\",\"name\":\"mech_loop\",\"properties\":[\"speed\",\"pid\"]}]}\n"
    )


def _sanitize_json_control_chars(text: str) -> str:
    """Escape literal control characters that appear inside JSON string values.

    LLMs occasionally return JSON with unescaped newlines / carriage returns /
    tabs inside string values, which breaks ``json.loads``.  This state-machine
    pass finds every ``"…"`` span and rewrites the offending bytes so that the
    result is standards-compliant JSON.
    """
    CONTROL_MAP = {
        '\n': '\\n',
        '\r': '\\r',
        '\t': '\\t',
        '\b': '\\b',
        '\f': '\\f',
    }
    out: list[str] = []
    in_string = False
    escape_next = False

    for ch in text:
        if escape_next:
            out.append(ch)
            escape_next = False
            continue

        if ch == '\\':
            out.append(ch)
            escape_next = True
            continue

        if ch == '"':
            in_string = not in_string
            out.append(ch)
            continue

        if in_string:
            ordinal = ord(ch)
            if ordinal <= 0x1F:
                out.append(CONTROL_MAP.get(ch, f'\\u{ordinal:04x}'))
                continue

        out.append(ch)

    return ''.join(out)


def parse_loop_json(text: str) -> dict[str, Any]:
    cleaned = strip_code_fence(text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        # LLM 返回的 JSON 字符串里可能夹带了未转义的控制字符，先清洗再重试
        cleaned = _sanitize_json_control_chars(cleaned)
        data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("model response is not a JSON object")
    return data


def validate_loop_selection(payload: dict[str, Any]) -> None:
    required_keys = ["requirement", "language", "selected_loops"]
    missing = [key for key in required_keys if key not in payload]
    if missing:
        raise ValueError(f"missing required keys: {', '.join(missing)}")

    selected_loops = payload.get("selected_loops")
    if not isinstance(selected_loops, list) or not selected_loops:
        raise ValueError("selected_loops must be a non-empty list")

    id_seen: set[str] = set()
    for item in selected_loops:
        if not isinstance(item, dict):
            raise ValueError("each selected loop must be an object")
        if set(item.keys()) != {"id", "name", "properties"}:
            raise ValueError("each selected loop must contain exactly id, name, and properties")

        loop_id = str(item.get("id") or "").strip()
        loop_name = str(item.get("name") or "").strip()
        properties = item.get("properties")

        if not re.match(r"^loop_[a-z0-9_]+$", loop_id):
            raise ValueError(f"invalid loop id format: {loop_id}")
        if not loop_name.endswith("_loop"):
            raise ValueError(f"invalid loop name format: {loop_name}")
        if loop_id in id_seen:
            raise ValueError(f"duplicate loop id: {loop_id}")
        if not isinstance(properties, list) or not properties:
            raise ValueError(f"properties must be a non-empty list for loop: {loop_name}")
        if not all(isinstance(prop, str) and prop.strip() for prop in properties):
            raise ValueError(f"properties must contain only non-empty strings for loop: {loop_name}")

        is_mech = "mech" in loop_name or "speed" in loop_name or "position" in loop_name
        if is_mech:
            if len(properties) not in {1, 2}:
                raise ValueError(f"mechanical loop properties must contain one or two items for loop: {loop_name}")
        else:
            if len(properties) != 1:
                raise ValueError(f"non-mechanical loop properties must contain exactly one item for loop: {loop_name}")
        id_seen.add(loop_id)


def _split_raw_properties(raw_properties: Any) -> list[str]:
    if isinstance(raw_properties, str):
        return [part.strip().lower() for part in re.split(r"[,/|]", raw_properties) if part.strip()]
    if isinstance(raw_properties, list):
        out: list[str] = []
        for prop in raw_properties:
            if isinstance(prop, str) and prop.strip():
                out.append(prop.strip().lower())
        return out
    return []


def _infer_mech_method(requirement: str, raw_props: list[str], *, original_requirement: str = "") -> str:
    # 最优先：从原始需求（中文 prompt）中提取"必须使用"的强制约束
    # LLM 输出的 requirement 是英文摘要，不含"必须使用"四个字，
    # 所以必须读原始输入。
    import re
    search_text = (original_requirement or "") + " " + (requirement or "")

    # 模式1：强制约束 "必须使用...：xxx" — 优先从原始需求匹配
    forced_match = re.search(r'必须使用[^：:]*[：:]\s*([a-zA-Z_]+)', search_text)
    if forced_match:
        forced_method = forced_match.group(1).strip().lower()
        if forced_method in MECH_METHODS:
            return forced_method

    # 模式2：LLM 输出的 raw_props 中有有效方法
    for prop in raw_props:
        if prop in MECH_METHODS:
            return prop

    # 模式3：从 search_text（拼接了中文原始需求）关键字推断
    low_req = (search_text or "").lower()
    if " smc" in f" {low_req}" or "滑模" in search_text:
        return "smc"
    if " ladrc" in f" {low_req}" or "adrc" in low_req or "自抗扰" in search_text or "线性自抗扰" in search_text:
        return "ladrc"
    if " pid" in f" {low_req}" or "比例积分" in search_text:
        return "pid"
    # MIT and anything else not in MECH_METHODS: fall back to the PID template.
    return "pid"


def _infer_mech_target(loop_name: str, raw_props: list[str]) -> str:
    for prop in raw_props:
        if prop in MECH_TARGETS:
            return prop

    low_name = (loop_name or "").lower()
    if "position" in low_name:
        return "position"
    return "speed"


def canonicalize_loop_selection(payload: dict[str, Any], *, original_requirement: str = "") -> dict[str, Any]:
    """Normalize loop ids to stable deterministic ids by loop name."""

    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    requirement = str(payload.get("requirement") or "")

    for item in payload.get("selected_loops") or []:
        loop_name = str(item.get("name") or "").strip().lower()
        if not loop_name or loop_name in seen_names:
            continue
        seen_names.add(loop_name)

        canonical_id = CANONICAL_LOOP_IDS.get(loop_name)
        if not canonical_id:
            # Keep unknown loop names deterministic across runs.
            digest = hashlib.sha1(loop_name.encode("utf-8")).hexdigest()[:8]
            canonical_id = f"loop_custom_{digest}"

        raw_props = _split_raw_properties(item.get("properties"))
        is_mech = "mech" in loop_name or "speed" in loop_name or "position" in loop_name

        if is_mech:
            mech_target = _infer_mech_target(loop_name, raw_props)
            mech_method = _infer_mech_method(requirement, raw_props, original_requirement=original_requirement)
            properties = [mech_target, mech_method]
        else:
            properties = list(LOOP_PROPERTY_LIBRARY.get(loop_name) or [])
            if not properties:
                if raw_props:
                    properties = [raw_props[0]]
                else:
                    properties = [f"{loop_name}_input"]

        normalized.append({"id": canonical_id, "name": loop_name, "properties": properties})

    # Keep output order deterministic from inner to outer loop.
    normalized.sort(key=lambda item: (LOOP_ORDER_RANK.get(item["name"], 99), item["id"]))

    out = {
        "requirement": payload.get("requirement"),
        "language": "en",
        "selected_loops": normalized,
    }
    return out


def _normalize_mechanical_loops(payload: dict[str, Any], *, original_requirement: str = "") -> dict[str, Any]:
    """Convert speed/position loops into a single mech loop for backward compatibility.

    Rules:
    - If any loop contains 'position' (in id or name), drop any 'speed' loops and keep a single 'mech_loop' with properties ['position', '<method>'].
    - Else if only 'speed' loops exist, rename them to a single 'mech_loop' with properties ['speed', '<method>'].
    - '<method>' is selected by LLM preference in properties first, then requirement inference fallback.
    - Preserve other loops unchanged.
    """
    loops = list(payload.get("selected_loops") or [])
    if not loops:
        return payload

    requirement = str(payload.get("requirement") or "")
    has_position = any(("position" in (l.get("name") or "").lower() or "position" in (l.get("id") or "").lower()) for l in loops)

    mech_method = "pid"
    for l in loops:
        raw_props = _split_raw_properties(l.get("properties"))
        if any(prop in MECH_METHODS for prop in raw_props):
            mech_method = _infer_mech_method(requirement, raw_props, original_requirement=original_requirement)
            break
    else:
        mech_method = _infer_mech_method(requirement, [], original_requirement=original_requirement)

    new_loops: list[dict[str, Any]] = []
    mech_added = False

    for l in loops:
        name = (l.get("name") or "").lower()
        lid = (l.get("id") or "").lower()
        if has_position:
            if "position" in name or "position" in lid:
                if not mech_added:
                    new_loops.append({"id": "loop_mech_001", "name": "mech_loop", "properties": ["position", mech_method]})
                    mech_added = True
                # skip duplicates
            elif "speed" in name or "speed" in lid:
                # drop speed when position exists
                continue
            else:
                new_loops.append(l)
        else:
            if "speed" in name or "speed" in lid:
                if not mech_added:
                    new_loops.append({"id": "loop_mech_001", "name": "mech_loop", "properties": ["speed", mech_method]})
                    mech_added = True
                # skip other speed loops
            else:
                new_loops.append(l)

    # If mech not added but there were speed/position names (edge case), add fallback
    if not mech_added and any(("speed" in (l.get("name") or "").lower() or "position" in (l.get("name") or "").lower()) for l in loops):
        new_loops.insert(0, {"id": "loop_mech_001", "name": "mech_loop", "properties": ["speed", mech_method]})

    # Ensure mech_loop always keeps two ordered attributes: [speed|position, pid|smc|ladrc]
    for loop in new_loops:
        if (loop.get("name") or "").lower() != "mech_loop":
            continue
        raw_props = _split_raw_properties(loop.get("properties"))
        target = _infer_mech_target("mech_loop", raw_props)
        method = _infer_mech_method(requirement, raw_props, original_requirement=original_requirement)
        # SMC is fundamentally a position-only controller — its step function
        # always computes x1 = position_error.  Speed-mode SMC does not exist.
        if method == "smc":
            target = "position"
        loop["properties"] = [target, method]

    # Ensure deterministic order using existing ranking
    new_loops.sort(key=lambda item: (LOOP_ORDER_RANK.get(item["name"], 99), item["id"]))
    payload["selected_loops"] = new_loops
    return payload


def select_loops(
    requirement: str,
    settings: dict[str, Any],
    chat_text_caller: Callable[[str, str, float], str] | None = None,
    temperature_override: float | None = None,
) -> dict[str, Any]:
    api_key = resolve_api_key(settings)
    if not api_key and chat_text_caller is None:
        raise RuntimeError("missing API key in llm settings or environment")

    system_prompt = settings.get("system_prompts", {}).get("loop_selector") or DEFAULT_SETTINGS["system_prompts"]["loop_selector"]
    temperature = float(temperature_override if temperature_override is not None else settings.get("temperature", 0.0))
    timeout = int(settings.get("timeout", 180))
    model = str(settings.get("model") or DEFAULT_SETTINGS["model"])
    base_url = str(settings.get("base_url") or DEFAULT_SETTINGS["base_url"])

    user_prompt = build_user_prompt(requirement)
    if chat_text_caller is not None:
        text = str(chat_text_caller(system_prompt, user_prompt, temperature) or "")
    else:
        response_json = call_chat(
            api_key=api_key,
            base_url=base_url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            timeout=timeout,
        )
        text = extract_text(response_json)
    if not text.strip():
        raise RuntimeError("empty model response")

    payload = parse_loop_json(text)
    validate_loop_selection(payload)
    normalized = canonicalize_loop_selection(payload, original_requirement=requirement)
    normalized = _normalize_mechanical_loops(normalized, original_requirement=requirement)
    return normalized


def export_json(
    output_path: Path,
    requirement: str,
    settings_path: str | Path | None = None,
    chat_text_caller: Callable[[str, str, float], str] | None = None,
    temperature_override: float | None = None,
) -> Path:
    settings = read_llm_settings(settings_path)
    payload = select_loops(
        requirement,
        settings,
        chat_text_caller=chat_text_caller,
        temperature_override=temperature_override,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export selected loop ids using a large language model.")
    parser.add_argument(
        "requirement",
        nargs="?",
        default="需要设计吸尘器电机控制器",
        help="Natural-language requirement for loop selection.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).with_name("controller_loop_ids.json"),
        help="Path to the JSON file to generate.",
    )
    parser.add_argument(
        "--llm-config",
        type=Path,
        default=default_settings_path(),
        help="Path to the LLM settings JSON file.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    exported = export_json(args.output, args.requirement, settings_path=args.llm_config)
    print(f"Exported selected loop ids to {exported}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
