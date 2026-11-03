"""Consistency check of a generated F280049C CCS project.

The control code (src/), the platform headers (xplt/ctrl_settings.h and the board header it
includes) and the SysConfig script (280049C_LaunchPad.syscfg) are written by different people at
different times. On pmsm_test1 they disagreed in ways that only showed on the board: dead-band
polarity for the gate driver, the ADC sampling point for low-side shunts, the eQEP counter
range. This module reads all of them and reports every mismatch it can detect.

It only reads the project and writes a report (hw_consistency_report.md in the project folder);
it never changes the project. Entry point: run_f280049c_consistency_check().
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

SYSCONFIG_SCRIPT = '280049C_LaunchPad.syscfg'
REPORT_NAME = 'hw_consistency_report.md'

LEVEL_TEXT = {'error': '错误', 'warning': '警告', 'info': '提示'}


@dataclass
class Finding:
    level: str  # 'error' | 'warning' | 'info'
    item: str
    message: str


# ---------------------------------------------------------------------------------------------
# .syscfg parsing


@dataclass
class SysConfig:
    values: dict[str, dict[str, Any]]  # instance variable -> {key: value}
    clock: dict[str, dict[str, Any]]   # clock tree node -> {key: value}

    def instance_by_name(self, name: str) -> str | None:
        for var, keys in self.values.items():
            if keys.get('$name') == name:
                return var
        return None

    def get(self, var: str, key: str, default: Any = None) -> Any:
        keys = self.values.get(var, {})
        if key in keys:
            return keys[key]
        # SysConfig "copy from another instance": fall back to the source instance
        if keys.get('copyUse') and keys.get('copyFrom'):
            source = self.instance_by_name(str(keys['copyFrom']))
            if source and source != var and key in self.values.get(source, {}):
                return self.values[source][key]
        return default


_RE_CLOCK_NODE = re.compile(r'^\s*const\s+(\w+)\s*=\s*system\.clockTree\["(\w+)"\]\s*;')
_RE_ASSIGN = re.compile(r'^\s*([A-Za-z_]\w*)((?:\.[\w$]+)+)\s*=\s*(.+?)\s*;?\s*$')


def _parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw.strip('"')


def parse_syscfg(text: str) -> SysConfig:
    clock_vars: dict[str, str] = {}
    values: dict[str, dict[str, Any]] = {}
    clock: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(('//', '/*', '*')):
            continue
        node = _RE_CLOCK_NODE.match(line)
        if node:
            clock_vars[node.group(1)] = node.group(2)
            clock.setdefault(node.group(2), {})
            continue
        if stripped.startswith('const '):
            continue
        assign = _RE_ASSIGN.match(line)
        if not assign:
            continue
        var, key, raw = assign.group(1), assign.group(2)[1:], assign.group(3)
        value = _parse_value(raw)
        if var in clock_vars:
            clock[clock_vars[var]][key] = value
        else:
            values.setdefault(var, {})[key] = value
    return SysConfig(values, clock)


# ---------------------------------------------------------------------------------------------
# C macro parsing (ctrl_settings.h + included board header)

_RE_DEFINE = re.compile(r'^\s*#\s*define\s+([A-Za-z_]\w*)(?!\()\s*(.*)$')
_RE_INCLUDE = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]')
_RE_FLOAT_SUFFIX = re.compile(r'(?<=[0-9.])[fFlLuU]+\b')


def _strip_comments(text: str) -> str:
    text = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
    return re.sub(r'//[^\n]*', '', text)


def _join_continuations(text: str) -> str:
    return re.sub(r'\\\r?\n', ' ', text)


def parse_macros(paths: list[Path]) -> dict[str, str]:
    """First definition wins (conditional blocks are not evaluated)."""
    macros: dict[str, str] = {}
    for path in paths:
        text = _strip_comments(_join_continuations(path.read_text(encoding='utf-8', errors='replace')))
        for line in text.splitlines():
            match = _RE_DEFINE.match(line)
            if match and match.group(1) not in macros:
                macros[match.group(1)] = match.group(2).strip()
    return macros


def platform_header_paths(xplt: Path) -> list[Path]:
    settings = xplt / 'ctrl_settings.h'
    paths = [settings]
    if settings.is_file():
        for line in _strip_comments(settings.read_text(encoding='utf-8', errors='replace')).splitlines():
            match = _RE_INCLUDE.match(line)
            if match and (xplt / match.group(1)).is_file():
                paths.append(xplt / match.group(1))
    return [path for path in paths if path.is_file()]


_ALLOWED_NODES = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Add, ast.Sub, ast.Mult,
                  ast.Div, ast.FloorDiv, ast.USub, ast.UAdd)


def eval_macro(name: str, macros: dict[str, str], _depth: int = 0) -> float | None:
    """Numeric value of a macro, following references to other macros; None if not numeric."""
    if name not in macros or _depth > 10:
        return None
    expr = _RE_FLOAT_SUFFIX.sub('', macros[name])
    for ref in set(re.findall(r'\b[A-Za-z_]\w*\b', expr)):
        value = eval_macro(ref, macros, _depth + 1)
        if value is None:
            return None
        expr = re.sub(rf'\b{ref}\b', repr(value), expr)
    try:
        tree = ast.parse(expr, mode='eval')
    except SyntaxError:
        return None
    if not all(isinstance(node, _ALLOWED_NODES) for node in ast.walk(tree)):
        return None
    try:
        return float(eval(compile(tree, '<macro>', 'eval'), {'__builtins__': {}}))
    except (ArithmeticError, TypeError, ValueError):
        return None


def macro_symbol(name: str, macros: dict[str, str]) -> str | None:
    """Symbolic value of a macro with the outer parentheses removed, e.g. CS_TOPOLOGY_LOW_SIDE."""
    if name not in macros:
        return None
    value = macros[name].strip()
    while value.startswith('(') and value.endswith(')'):
        value = value[1:-1].strip()
    return value


# ---------------------------------------------------------------------------------------------
# Derived quantities


def _divider(text: Any, default: int) -> int:
    match = re.search(r'(\d+)$', str(text or ''))
    return int(match.group(1)) if match else default


def _epwm_number(cfg: SysConfig, var: str) -> int | None:
    match = re.fullmatch(r'EPWM(\d+)', str(cfg.get(var, 'epwm.$assign', '')))
    return int(match.group(1)) if match else None


def _instance_for_base(cfg: SysConfig, macros: dict[str, str], macro: str) -> tuple[str | None, str | None]:
    """'PHASE_U_BASE' -> ('EPWM_J4_PHASE_U', 'epwm6')."""
    symbol = macro_symbol(macro, macros)
    if not symbol or not symbol.endswith('_BASE'):
        return None, None
    name = symbol[:-len('_BASE')]
    return name, cfg.instance_by_name(name)


def sysclk_mhz(cfg: SysConfig, xtal_mhz: float | None) -> float | None:
    source = cfg.clock.get('OSCCLKSRCSEL', {}).get('inputSelect', 'INTOSC2')
    if 'XTAL' in str(source).upper():
        osc = xtal_mhz if xtal_mhz is not None else cfg.clock.get('XTAL', {}).get('XTAL_Freq')
    else:
        osc = 10.0  # INTOSC1/2
    imult = cfg.clock.get('PLL_IMULT', {}).get('multiplyValue')
    if osc is None or imult is None:
        return None
    fmult = float(cfg.clock.get('PLL_FMULT', {}).get('multiplyValue', 0) or 0)
    refdiv = float(cfg.clock.get('PLL_REFDIV', {}).get('divideValue', 1) or 1)
    odiv = float(cfg.clock.get('PLL_ODIV', {}).get('divideValue', 1) or 1)
    sysdiv = float(cfg.clock.get('SYSCLKDIVSEL', {}).get('divideValue', 2) or 2)
    return float(osc) * (float(imult) + fmult) / refdiv / odiv / sysdiv


def epwm_frequency_hz(cfg: SysConfig, var: str, sysclk: float) -> float | None:
    period = cfg.get(var, 'epwmTimebase_period')
    if not period:
        return None
    epwmclk = sysclk * 1e6 / float(cfg.clock.get('EPWMCLKDIV', {}).get('divideValue', 1) or 1)
    tbclk = epwmclk / _divider(cfg.get(var, 'epwmTimebase_hsClockDiv'), 2) / _divider(
        cfg.get(var, 'epwmTimebase_clockDiv'), 1)
    mode = str(cfg.get(var, 'epwmTimebase_counterMode', 'EPWM_COUNTER_MODE_UP'))
    if mode.endswith('UP_DOWN'):
        return tbclk / (2.0 * float(period))
    return tbclk / (float(period) + 1.0)


def deadband_mode(cfg: SysConfig, var: str) -> str:
    """'AHC' / 'ALC' / 'AH' / 'AL' (both edges delayed), or 'other'."""
    if not (cfg.get(var, 'epwmDeadband_enableRED') and cfg.get(var, 'epwmDeadband_enableFED')):
        return 'other'
    red_low = str(cfg.get(var, 'epwmDeadband_polarityRED', '')).endswith('ACTIVE_LOW')
    fed_low = str(cfg.get(var, 'epwmDeadband_polarityFED', '')).endswith('ACTIVE_LOW')
    return {(False, True): 'AHC', (True, False): 'ALC', (False, False): 'AH', (True, True): 'AL'}[
        (red_low, fed_low)]


def low_side_window_centre(cfg: SysConfig, var: str, a_drives_low_side: bool) -> str | None:
    """'ZERO' or 'PERIOD': where the low side conducts (up-down count, AQ on CMPA)."""
    up = str(cfg.get(var, 'epwmActionQualifier_EPWM_AQ_OUTPUT_A_ON_TIMEBASE_UP_CMPA', ''))
    down = str(cfg.get(var, 'epwmActionQualifier_EPWM_AQ_OUTPUT_A_ON_TIMEBASE_DOWN_CMPA', ''))
    if up.endswith('HIGH') and down.endswith('LOW'):
        a_high_at = 'PERIOD'
    elif up.endswith('LOW') and down.endswith('HIGH'):
        a_high_at = 'ZERO'
    else:
        return None
    a_low_at = 'ZERO' if a_high_at == 'PERIOD' else 'PERIOD'
    # The dead-band polarity is checked separately; with the right one the switch on the A channel
    # conducts while the AQ output A is high and the switch on the B channel while it is low.
    return a_high_at if a_drives_low_side else a_low_at


# ---------------------------------------------------------------------------------------------
# Checks


def check_f280049c_consistency(project_root: Path) -> list[Finding]:
    project_root = Path(project_root)
    findings: list[Finding] = []
    syscfg_path = project_root / SYSCONFIG_SCRIPT
    xplt = project_root / 'xplt'
    if not syscfg_path.is_file() or not (xplt / 'ctrl_settings.h').is_file():
        return [Finding('warning', '工程文件', f'缺少 {SYSCONFIG_SCRIPT} 或 xplt/ctrl_settings.h，未检查')]

    cfg = parse_syscfg(syscfg_path.read_text(encoding='utf-8', errors='replace'))
    headers = platform_header_paths(xplt)
    macros = parse_macros(headers)
    board = ', '.join(path.name for path in headers[1:]) or '（未找到板级头文件）'

    # --- PWM channels
    phase_vars: dict[str, str] = {}
    for phase in ('U', 'V', 'W'):
        name, var = _instance_for_base(cfg, macros, f'PHASE_{phase}_BASE')
        if var is None:
            findings.append(Finding('error', 'PWM 通道',
                                    f'PHASE_{phase}_BASE ({name}) 在 .syscfg 中没有对应的 EPWM 实例'))
        else:
            phase_vars[phase] = var
    u_var = phase_vars.get('U')

    # --- clock / PWM frequency
    xtal_label = cfg.clock.get('XTAL', {}).get('XTAL_Freq')
    xtal_board = eval_macro('CTRL_BOARD_XTAL_FREQ_MHZ', macros)
    sysclk = sysclk_mhz(cfg, xtal_board)
    if xtal_board is not None and xtal_label is not None and float(xtal_label) != xtal_board:
        label_sysclk = sysclk_mhz(cfg, float(xtal_label))
        findings.append(Finding(
            'info', '时钟',
            f'.syscfg 中晶振标注 {xtal_label} MHz，板上实际 {xtal_board:g} MHz（CTRL_BOARD_XTAL_FREQ_MHZ）：'
            f'实际 SYSCLK {sysclk:g} MHz。SysConfig 按标注值计算的派生量（DEVICE_SYSCLK_FREQ、'
            f'SCI 波特率等）以 {label_sysclk:g} MHz 为准，实际值是其 {sysclk / label_sysclk:.3g} 倍。'
            if sysclk and label_sysclk else
            f'.syscfg 中晶振标注 {xtal_label} MHz，板上实际 {xtal_board:g} MHz。'))
    controller_hz = eval_macro('CONTROLLER_FREQUENCY', macros)
    if u_var and sysclk:
        pwm_hz = epwm_frequency_hz(cfg, u_var, sysclk)
        prescale = float(cfg.get(u_var, 'epwmEventTrigger_EPWM_SOC_A_triggerEventPrescalar', 1) or 1)
        if pwm_hz and controller_hz:
            isr_hz = pwm_hz / prescale
            if abs(isr_hz - controller_hz) > 0.01 * controller_hz:
                mismatch = (f'SYSCLK {sysclk:g} MHz，PWM {pwm_hz / 1e3:g} kHz，ADC/控制中断 {isr_hz / 1e3:g} kHz，'
                            f'与 CONTROLLER_FREQUENCY {controller_hz / 1e3:g} kHz 不符')
                if xtal_board is not None:
                    findings.append(Finding(
                        'error', 'PWM / 中断频率',
                        f'按板上晶振 {xtal_board:g} MHz 计算：{mismatch}。所有离散化参数（电流环、速度计算、'
                        f'斜坡）都会按错误的周期计算。'))
                else:
                    findings.append(Finding(
                        'warning', 'PWM / 中断频率',
                        f'按 .syscfg 标注的晶振 {xtal_label} MHz 计算：{mismatch}。若板上晶振与标注不同'
                        f'（LAUNCHXL-F280049C 为 20 MHz），请在 xplt/ctrl_settings.h 定义 CTRL_BOARD_XTAL_FREQ_MHZ。'))
            else:
                findings.append(Finding(
                    'info', 'PWM / 中断频率',
                    f'SYSCLK {sysclk:g} MHz，PWM {pwm_hz / 1e3:g} kHz，控制中断 {isr_hz / 1e3:g} kHz，'
                    f'与 CONTROLLER_FREQUENCY 一致（假定 EPWMCLK = SYSCLK）。'))
    elif u_var:
        findings.append(Finding('info', 'PWM / 中断频率', '.syscfg 未给出完整的时钟树，未核对 PWM 频率'))

    # --- PWM full scale and dead time
    cmp_max = eval_macro('CTRL_PWM_CMP_MAX', macros)
    if u_var and cmp_max is not None:
        period = cfg.get(u_var, 'epwmTimebase_period')
        if period and cmp_max not in (float(period), float(period) - 1):
            findings.append(Finding('warning', 'PWM 满量程',
                                    f'CTRL_PWM_CMP_MAX = {cmp_max:g}，EPWM 周期 TBPRD = {period}：调制比例会偏差'))
    db_cmp = eval_macro('CTRL_PWM_DEADBAND_CMP', macros)
    if db_cmp is not None:
        for phase, var in phase_vars.items():
            red, fed = cfg.get(var, 'epwmDeadband_delayRED'), cfg.get(var, 'epwmDeadband_delayFED')
            if red is not None and fed is not None and (float(red) != db_cmp or float(fed) != db_cmp):
                findings.append(Finding('info', '死区时间',
                                        f'{phase} 相 RED/FED = {red}/{fed}，CTRL_PWM_DEADBAND_CMP = {db_cmp:g}'
                                        '（死区补偿使用后者）'))

    # --- dead-band polarity vs gate driver
    active_low = eval_macro('MY_BOARD_GATE_INPUT_ACTIVE_LOW', macros)
    a_low_side = eval_macro('MY_BOARD_PWM_A_DRIVES_LOW_SIDE', macros)
    if active_low is None:
        findings.append(Finding('info', '死区极性',
                                f'{board} 未定义 MY_BOARD_GATE_INPUT_ACTIVE_LOW，未核对死区极性'))
    else:
        expected = 'ALC' if active_low else 'AHC'
        driver = (macro_symbol('MY_BOARD_GATE_DRIVER_IC', macros) or '').strip('"')
        for phase, var in phase_vars.items():
            mode = deadband_mode(cfg, var)
            if mode != expected:
                findings.append(Finding(
                    'error', '死区极性',
                    f'{phase} 相 ({cfg.get(var, "$name")}) 死区模式为 {mode}，驱动 {driver} 输入'
                    f'{"低" if active_low else "高"}有效时应为 {expected}'
                    + ('（AHC 用在低有效驱动上，每个开关沿都会给出上下管同时导通的指令，桥臂电压反向）'
                       if active_low and mode == 'AHC' else '')))

    # --- ADC trigger source and sampling point
    if u_var:
        u_number = _epwm_number(cfg, u_var)
        expected_trigger = f'ADC_TRIGGER_EPWM{u_number}_SOCA' if u_number else None
        if not cfg.get(u_var, 'epwmEventTrigger_EPWM_SOC_A_triggerEnable'):
            findings.append(Finding('error', 'ADC 触发', f'U 相 EPWM ({cfg.get(u_var, "$name")}) 未使能 SOCA'))
        wrong = []
        for var, keys in cfg.values.items():
            for soc in keys.get('enabledSOCs', []) if isinstance(keys.get('enabledSOCs'), list) else []:
                index = soc.rsplit('NUMBER', 1)[-1]
                trigger = keys.get(f'soc{index}Trigger', 'ADC_TRIGGER_SW_ONLY')
                if expected_trigger and trigger != expected_trigger:
                    wrong.append(f'{keys.get("$name", var)} SOC{index} ({keys.get(f"soc{index}Name", "")}): {trigger}')
        if wrong:
            findings.append(Finding('error', 'ADC 触发',
                                    f'应由 U 相 EPWM 的 SOCA（{expected_trigger}）触发，以下 SOC 不是：'
                                    + '；'.join(wrong)))
        topology = macro_symbol('MY_BOARD_PH_CURRENT_SENSE_TOPOLOGY', macros)
        source = str(cfg.get(u_var, 'epwmEventTrigger_EPWM_SOC_A_triggerSource', ''))
        if topology == 'CS_TOPOLOGY_LOW_SIDE':
            if a_low_side is None:
                findings.append(Finding('info', 'ADC 采样时刻',
                                        f'{board} 未定义 MY_BOARD_PWM_A_DRIVES_LOW_SIDE，未核对采样时刻'))
            else:
                centre = low_side_window_centre(cfg, u_var, bool(a_low_side))
                if centre is None:
                    findings.append(Finding('info', 'ADC 采样时刻', '无法从动作限定器推出下管导通窗口，未核对'))
                elif source != f'EPWM_SOC_TBCTR_{centre}':
                    findings.append(Finding(
                        'error', 'ADC 采样时刻',
                        f'低边分流电阻只在下管导通时有电流信号；按动作限定器与 A/B 接线，下管导通窗口中心在 '
                        f'TBCTR = {centre}，但 SOCA 触发点为 {source or "未设置"}。在上管导通期采样只能读到'
                        f'放大器滤波的衰减尾巴，测量值偏小，电流环会把实际电流推高（pmsm_test1 约 10 倍）。'))
        elif source and source not in ('EPWM_SOC_TBCTR_ZERO', 'EPWM_SOC_TBCTR_PERIOD'):
            findings.append(Finding('info', 'ADC 采样时刻', f'SOCA 触发点为 {source}'))

    # --- ADC / DAC reference
    asys = next((keys for keys in cfg.values.values() if 'analogReference' in keys
                 or 'analogReferenceVoltage' in keys), {})
    reference = asys.get('analogReference', 'EXTERNAL')
    adc_ref = eval_macro('CTRL_ADC_VOLTAGE_REF', macros)
    if str(reference).upper() == 'INTERNAL':
        internal_range = {'1P65': 3.3, '2P5': 2.5}.get(str(asys.get('analogReferenceVoltage', '1P65')))
        findings.append(Finding(
            'warning', 'ADC 基准',
            f'.syscfg 使用内部基准（量程 {internal_range} V），内部基准会驱动 VREFHI 引脚：板上 VREFHI '
            f'若接了外部 3.3 V（MONKEY / LaunchPad 跳线），必须改为外部基准。'))
        if adc_ref is not None and internal_range is not None and abs(adc_ref - internal_range) > 1e-3:
            findings.append(Finding('error', 'ADC 基准',
                                    f'CTRL_ADC_VOLTAGE_REF = {adc_ref:g} V 与内部基准量程 {internal_range} V 不符'))
        for var, keys in cfg.values.items():
            if keys.get('referenceVoltage') == 'DAC_REF_ADC_VREFHI' and str(keys.get('gainMode', '')).find('2') < 0:
                findings.append(Finding('warning', 'DAC 基准',
                                        f'{keys.get("$name", var)} 以 VREFHI 为基准、增益 1，与内部基准组合时 '
                                        'SysConfig 会报错（需外部基准或 DAC 增益 2）'))

    # --- udc scaling vs the bus over/under-voltage limits in src/ctl_main.c
    peripheral = xplt / 'xplt.peripheral.c'
    if peripheral.is_file():
        text = _strip_comments(peripheral.read_text(encoding='utf-8', errors='replace'))
        match = re.search(r'CTRL_DC_VOLTAGE_SENSITIVITY\s*,\s*([^)]+?)\s*\)', text)
        udc_base = match.group(1).strip() if match else None
        if udc_base and udc_base not in ('CTRL_VOLTAGE_BASE', 'CTRL_DCBUS_VOLTAGE_PU_BASE') \
                and 'CTRL_DCBUS_VOLTAGE_PU_BASE' not in macros:
            findings.append(Finding(
                'error', '母线电压基值',
                f'xplt.peripheral.c 按 {udc_base} 换算 udc，但 ctrl_settings.h 没有定义 CTRL_DCBUS_VOLTAGE_PU_BASE：'
                f'ctl_main.c 会按 CTRL_VOLTAGE_BASE 计算过/欠压阈值，阈值与实际母线电压对不上。'
                f'请加 #define CTRL_DCBUS_VOLTAGE_PU_BASE ({udc_base})，并让 xplt.peripheral.c 引用它。'))

    # --- encoder counter range
    enc_fs = eval_macro('CTRL_POS_ENC_FS', macros)
    qep_name, qep_var = _instance_for_base(cfg, macros, 'EQEP_Encoder_BASE')
    if enc_fs is not None and qep_var is not None:
        qposmax = cfg.get(qep_var, 'positionCounterMax')
        if qposmax is None or float(qposmax) != enc_fs - 1:
            findings.append(Finding('error', '编码器',
                                    f'{qep_name} positionCounterMax = {qposmax}，应为 CTRL_POS_ENC_FS - 1 = '
                                    f'{enc_fs - 1:g}（否则每转多/少计数，电角度逐圈漂移）'))
    elif enc_fs is not None and 'EQEP_Encoder_BASE' in macros:
        findings.append(Finding('warning', '编码器', f'EQEP_Encoder_BASE ({qep_name}) 在 .syscfg 中没有对应实例'))

    return findings


def format_report(project_root: Path, findings: list[Finding]) -> str:
    order = {'error': 0, 'warning': 1, 'info': 2}
    counts = {level: sum(1 for f in findings if f.level == level) for level in order}
    lines = [
        '# F280049C 工程一致性检查',
        '',
        f'工程：`{Path(project_root).resolve()}`',
        '',
        '由 Competition/f280049c_consistency.py 在生成/打开工程时写出，只读检查，不修改工程。',
        '核对 280049C_LaunchPad.syscfg 与 xplt/ctrl_settings.h、板级头文件之间的一致性。',
        '',
        f'错误 {counts["error"]}，警告 {counts["warning"]}，提示 {counts["info"]}。',
        '',
        '| 级别 | 项目 | 说明 |',
        '| --- | --- | --- |',
    ]
    for finding in sorted(findings, key=lambda f: order.get(f.level, 3)):
        lines.append(f'| {LEVEL_TEXT.get(finding.level, finding.level)} | {finding.item} | '
                     f'{finding.message.replace("|", "/")} |')
    return '\n'.join(lines) + '\n'


def run_f280049c_consistency_check(project_root: Path, *, echo: bool = True,
                                   write_report: bool = True) -> list[Finding]:
    """Check the project, write hw_consistency_report.md and print errors / warnings. Never raises."""
    project_root = Path(project_root)
    try:
        findings = check_f280049c_consistency(project_root)
    except Exception as exc:  # the check must never block project generation
        findings = [Finding('warning', '一致性检查', f'检查失败：{exc!r}')]
    if write_report:
        try:
            (project_root / REPORT_NAME).write_text(format_report(project_root, findings), encoding='utf-8')
        except OSError as exc:
            findings.append(Finding('warning', '一致性检查', f'报告写入失败：{exc}'))
    if echo:
        for finding in findings:
            if finding.level in ('error', 'warning'):
                print(f'  [f280049c {LEVEL_TEXT[finding.level]}] {finding.item}：{finding.message}')
    return findings
