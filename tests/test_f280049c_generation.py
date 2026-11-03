"""Generated control code and F280049C hardware template stay consistent with the board.

Run with: python -m unittest tests.test_f280049c_generation
Covers the fixes from the pmsm_test1 bring-up (2026-11): output gating, BUILD_LEVEL bring-up
branches, current-loop gains relative to GMP auto-tuning, and the .syscfg consistency check.
"""
from pathlib import Path
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'Generate'))

import merge_loop_ids_into_ctl_main as merger  # noqa: E402
from Competition.f280049c_consistency import check_f280049c_consistency  # noqa: E402
from Competition.parameter_seeder import seed_parameters  # noqa: E402

EXAMPLE = ROOT / 'Generate/Example'
TEMPLATE = EXAMPLE / 'mcs_pmsm_nt/project/f280049c'
SIMULATE = EXAMPLE / 'mcs_pmsm_nt/project/simulate'

LOOPS = {
    'pid_speed': [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
                  {'id': 'm', 'name': 'mech_loop', 'properties': ['speed', 'pid']}],
    'pid_position': [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
                     {'id': 'm', 'name': 'mech_loop', 'properties': ['position', 'pid']}],
    'smc': [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
            {'id': 'm', 'name': 'mech_loop', 'properties': ['speed', 'smc']}],
    'ladrc_spd': [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
                  {'id': 'm', 'name': 'mech_loop', 'properties': ['speed', 'ladrc']}],
    'ladrc_pos': [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
                  {'id': 'm', 'name': 'mech_loop', 'properties': ['position', 'ladrc']}],
    'current_only_ramp': [{'id': 'c', 'name': 'current_loop', 'properties': ['simulate_speed']}],
}


def generate(directory: Path, loops) -> dict:
    ids = directory / 'ids.json'
    ids.write_text(json.dumps({'selected_loops': loops}), encoding='utf-8')
    merger.main(ids, EXAMPLE / 'ctl_main.c', directory / 'ctl_main.c',
                header_template_path=EXAMPLE / 'ctl_main.h', header_output_path=directory / 'ctl_main.h',
                paras_template_path=EXAMPLE / 'paras.h', paras_output_path=directory / 'paras.generated.h')
    return {name: (directory / name).read_text(encoding='utf-8')
            for name in ('ctl_main.c', 'ctl_main.h', 'paras.generated.h')}


def preprocessor_depth_ok(text: str) -> bool:
    depth = 0
    for line in text.splitlines():
        if re.match(r'\s*#\s*if', line):
            depth += 1
        elif re.match(r'\s*#\s*endif', line):
            depth -= 1
        if depth < 0:
            return False
    return depth == 0


def find_gmp_root() -> Path | None:
    candidates = [os.environ.get('GMP_PRO_LOCATION'), ROOT.parent / 'gmp_pro', ROOT.parents[1] / 'gmp_pro']
    for candidate in candidates:
        if candidate and (Path(candidate) / 'gmp_core.h').is_file():
            return Path(candidate)
    return None


class GeneratedControlCodeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def generate(self, mode):
        directory = self.root / mode
        directory.mkdir()
        return generate(directory, LOOPS[mode])

    def test_controllers_only_run_with_output_enabled(self):
        out = self.generate('pid_speed')
        header = out['ctl_main.h']
        gate = header.index('if (flag_system_running)')
        start = header.index('// Start Motor Control')
        end = header.index('// End Motor Control')
        idle = header.index('clear_all_controllers();', end)
        self.assertLess(gate, start)
        self.assertLess(end, idle)
        self.assertIn('spwm.vab0_out.dat[phase_alpha] = 0;', header)
        # the speed controller is compiled for the full build only, indented like its markers
        body = header[start:end]
        self.assertIn('#if BUILD_LEVEL > 3\n            ctl_step_mech_ctrl(&mech_ctrl);', body)
        enable = re.search(r'void ctl_enable_pwm\(\)\n\{(.*?)\n\}', out['ctl_main.c'], re.S).group(1)
        self.assertLess(enable.index('clear_all_controllers();'), enable.index('flag_system_running = 1;'))
        self.assertIn('ctl_clear_mtr_protect(&protection);', enable)
        self.assertLess(enable.index('flag_system_running = 1;'), enable.index('ctl_fast_enable_output();'))

    def test_build_levels_and_single_target_velocity(self):
        out = self.generate('pid_speed')
        source = out['ctl_main.c']
        for level in ('#if BUILD_LEVEL == 1', '#elif BUILD_LEVEL == 2', '#elif BUILD_LEVEL == 3'):
            self.assertIn(level, source)
        self.assertIn('#if BUILD_LEVEL <= 2\n', source)
        self.assertIn('&rg.enc', source)
        self.assertIn('&pos_enc.encif, &spd_enc.encif);\n#endif // BUILD_LEVEL', source)
        # Competition/competition_workspace.py rewrites exactly this call with the target speed
        self.assertEqual(len(re.findall(r'ctl_set_(?:mech|ladrc)_target_velocity\s*\(', source)), 1)

    def test_smc_is_switched_on_again_after_clear(self):
        source = self.generate('smc')['ctl_main.c']
        enable = re.search(r'void ctl_enable_pwm\(\)\n\{(.*?)\n\}', source, re.S).group(1)
        self.assertIn('\n    ctl_enable_smc_mech_ctrl(&smc_ctrl);', enable)
        self.assertLess(enable.index('flag_system_running = 1;'), enable.index('ctl_enable_smc_mech_ctrl'))
        # last step: a platform ctl_fast_enable_output() that clears controllers cannot undo it
        self.assertLess(enable.index('ctl_fast_enable_output();'), enable.index('ctl_enable_smc_mech_ctrl'))

    def test_platform_output_enable_only_touches_hardware(self):
        interface = (TEMPLATE / 'xplt/xplt.ctl_interface.h').read_text(encoding='utf-8')
        body = re.search(r'void ctl_fast_enable_output\(\)\n\{(.*?)\n\}', interface, re.S).group(1)
        active = [line for line in body.splitlines() if not line.strip().startswith('//')]
        self.assertFalse(any('clear_all_controllers' in line for line in active))

    def test_protection_runs_while_output_enabled(self):
        header = self.generate('pid_speed')['ctl_main.h']
        block = header[header.index('#ifdef ENABLE_MOTOR_FAULT_PROTECTION'):]
        block = block[:block.index('#endif // ENABLE_MOTOR_FAULT_PROTECTION')]
        self.assertIn('if (flag_system_running)', block)
        self.assertIn('protection.error_mask.all &= ~((uint32_t)MTR_PROT_DEVIATION);', block)
        self.assertIn('ctl_step_mtr_protect_fast(&protection) || ctl_dispatch_mtr_protect_slow(&protection)', block)

    def test_unsupported_mech_method_is_refused(self):
        directory = self.root / 'mit'
        directory.mkdir()
        loops = [{'id': 'c', 'name': 'current_loop', 'properties': ['real_speed']},
                 {'id': 'm', 'name': 'mech_loop', 'properties': ['speed', 'mit']}]
        with self.assertRaises(ValueError):
            generate(directory, loops)
        self.assertFalse((directory / 'ctl_main.c').exists())

    def test_loop_selection_does_not_offer_mit(self):
        try:
            import controller_loop_id_exporter as exporter
        except ImportError as exc:  # optional runtime dependencies of the exporter
            self.skipTest(str(exc))
        self.assertNotIn('mit', exporter.MECH_METHODS)
        self.assertEqual(exporter._infer_mech_method('speed control', ['speed', 'mit']), 'pid')
        self.assertEqual(exporter._infer_mech_method('必须使用：mit', []), 'pid')

    def test_current_gains_are_factors_on_auto_tuning(self):
        for mode in ('pid_speed', 'smc', 'ladrc_spd'):
            paras = self.generate(mode)['paras.generated.h']
            self.assertIn('#define CUR_KP_SCALE 1.0f', paras)
            self.assertIn('#define CUR_KI_SCALE 1.0f', paras)
            self.assertNotRegex(paras, r'#define CUR_K[PI] ')
        source = (EXAMPLE / 'ctl_main.c').read_text(encoding='utf-8')
        tuning = source.index('ctl_auto_tuning_foc_core(&mtr_ctrl_init);')
        self.assertLess(tuning, source.index('mtr_ctrl_init.kpd = mtr_ctrl_init.kpd * CUR_KP_SCALE;'))
        self.assertIn('mtr_ctrl_init.v_bus = CTRL_DCBUS_VOLTAGE;', source)
        self.assertIn('mtr_ctrl_init.v_phase_limit = CTRL_VOLTAGE_BASE / 1.41421356f;', source)

    def test_bus_voltage_limits_follow_platform_scaling(self):
        source = (EXAMPLE / 'ctl_main.c').read_text(encoding='utf-8')
        self.assertIn('ctl_set_mtr_protect_ov(&protection, real2ctrl(bus_ov_v / CTRL_DCBUS_VOLTAGE_PU_BASE));', source)
        for platform, peripheral in (('simulate', 'xplt.peripheral.cpp'), ('f280049c', 'xplt.peripheral.c')):
            xplt = EXAMPLE / 'mcs_pmsm_nt/project' / platform / 'xplt'
            self.assertIn('#define CTRL_DCBUS_VOLTAGE_PU_BASE', (xplt / 'ctrl_settings.h').read_text(encoding='utf-8'))
            self.assertIn('CTRL_DC_VOLTAGE_SENSITIVITY, CTRL_DCBUS_VOLTAGE_PU_BASE)',
                          (xplt / peripheral).read_text(encoding='utf-8'))

    def test_all_modes_have_balanced_preprocessor_blocks(self):
        for mode in LOOPS:
            out = self.generate(mode)
            for name in ('ctl_main.c', 'ctl_main.h'):
                self.assertTrue(preprocessor_depth_ok(out[name]), f'{mode}/{name}')

    def test_seeder_keeps_current_loop_factors(self):
        out = self.generate('pid_speed')
        header = self.root / 'pid_speed' / 'paras.generated.h'
        for index in (1, 2, 3, 4):
            header.write_text(out['paras.generated.h'], encoding='utf-8')
            report = seed_parameters(header, index, None)
            values = {item['name']: item['new_value'] for item in report['parameters']}
            self.assertEqual(values['CUR_KP_SCALE'], 1.0)
            self.assertEqual(values['CUR_KI_SCALE'], 1.0)

    @unittest.skipUnless(shutil.which('gcc') and find_gmp_root(), 'needs gcc and gmp_pro')
    def test_generated_code_compiles_against_sil_platform(self):
        gmp = find_gmp_root()
        xplt = self.root / 'xplt'
        shutil.copytree(SIMULATE / 'xplt', xplt)
        settings = xplt / 'ctrl_settings.h'
        original = settings.read_text(encoding='utf-8', errors='replace')
        for mode in LOOPS:
            directory = self.root / mode
            directory.mkdir()
            generate(directory, LOOPS[mode])
            for level in (1, 2, 3, 4):
                settings.write_text(re.sub(r'#define BUILD_LEVEL \(\d+\)', f'#define BUILD_LEVEL ({level})',
                                           original), encoding='utf-8')
                result = subprocess.run(
                    ['gcc', '-fsyntax-only', '-std=gnu11', '-Wall', '-Wno-unused-variable', '-Dprintf_s=printf',
                     '-Wno-unused-function', f'-I{directory}', f'-I{xplt}', f'-I{gmp}',
                     f'-I{gmp / "csp/linux_simulink"}', f'-I{gmp / "csp/null"}', str(directory / 'ctl_main.c')],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, f'{mode} level {level}: {result.stderr[-2000:]}')
                self.assertNotIn('warning', result.stderr, f'{mode} level {level}')


def compile_sil_smoke(work: Path, gmp: Path, directory: Path) -> Path | None:
    """Build tests/sil_smoke/harness.cpp against generated code; None when sources are unavailable."""
    sources = SIMULATE / 'gmp_src_mgr' / 'gmp_src'
    if not sources.is_dir():
        return None
    harness = ROOT / 'tests' / 'sil_smoke'
    shutil.copytree(SIMULATE / 'xplt', work / 'xplt')
    for name in ('user_main.c', 'user_main.h'):
        shutil.copy2(EXAMPLE / name, directory / name)
    includes = [f'-I{directory}', f'-I{work / "xplt"}', f'-I{gmp}', f'-I{gmp / "csp/linux_simulink"}',
                f'-I{harness / "stub"}', '-Dprintf_s=printf', '-w', '-O1']
    skip = ('windows_', 'stm32', 'spc6l64')
    objects = []
    c_files = [p for p in sources.glob('*.c') if not p.name.startswith(skip)]
    c_files += [directory / 'ctl_main.c', directory / 'user_main.c']
    for index, source in enumerate(c_files):
        obj = work / f'{index}_{source.stem}.o'
        subprocess.run(['gcc', '-c', '-std=gnu11', *includes, str(source), '-o', str(obj)], check=True,
                       capture_output=True)
        objects.append(str(obj))
    for source in (work / 'xplt' / 'xplt.peripheral.cpp', harness / 'harness.cpp'):
        obj = work / f'{source.stem}.o'
        subprocess.run(['g++', '-c', '-std=gnu++17', *includes, str(source), '-o', str(obj)], check=True,
                       capture_output=True)
        objects.append(str(obj))
    binary = work / 'sim'
    subprocess.run(['g++', *objects, '-o', str(binary), '-lm'], check=True, capture_output=True)
    return binary


class SilSmokeTests(unittest.TestCase):
    """Closed-loop run of the generated controller on the simulate platform with a simple plant."""

    @unittest.skipUnless(shutil.which('gcc') and shutil.which('g++') and find_gmp_root() and os.name != 'nt',
                         'needs gcc/g++, gmp_pro and a POSIX host')
    def test_speed_loop_enables_and_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            directory = work / 'src'
            directory.mkdir()
            generate(directory, LOOPS['pid_speed'])
            source = directory / 'ctl_main.c'
            source.write_text(source.read_text(encoding='utf-8').replace(
                'ctl_set_mech_target_velocity(&mech_ctrl, 0.1);',
                'ctl_set_mech_target_velocity(&mech_ctrl, 0.333333f);'), encoding='utf-8')
            try:
                binary = compile_sil_smoke(work, find_gmp_root(), directory)
            except subprocess.CalledProcessError as exc:
                self.fail(f'build failed: {exc.stderr.decode(errors="replace")[-2000:]}')
            if binary is None:
                self.skipTest('simulate/gmp_src_mgr/gmp_src has not been deployed')
            output = subprocess.run([str(binary), '1.5'], capture_output=True, text=True, timeout=120).stdout
            result = re.search(r'RESULT state=(\d+) run=(\d+) err=0x([0-9a-f]+) w=([-\d.]+)', output)
            self.assertIsNotNone(result, output[-2000:])
            state, running, error, speed = int(result[1]), int(result[2]), int(result[3], 16), float(result[4])
            # CiA402 OPERATION_ENABLED, no protection fault, motor accelerated towards 104.7 rad/s
            self.assertEqual((state, running, error), (4, 1, 0), output[-2000:])
            self.assertGreater(speed, 50.0)
            # simulation enables right after the ADC calibration (no 4 x 100 ms CiA402 delays)
            enabled = re.search(r'^t=([\d.]+) state=4 run=1', output, re.M)
            self.assertIsNotNone(enabled, output[-2000:])
            self.assertLess(float(enabled[1]), 0.45)


class F280049cConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.project = Path(self.temporary.name) / 'f280049c'
        self.project.mkdir()
        shutil.copy2(TEMPLATE / '280049C_LaunchPad.syscfg', self.project)
        shutil.copytree(TEMPLATE / 'xplt', self.project / 'xplt')
        self.syscfg = self.project / '280049C_LaunchPad.syscfg'

    def tearDown(self):
        self.temporary.cleanup()

    def findings(self, level=None):
        found = check_f280049c_consistency(self.project)
        return [f for f in found if level is None or f.level == level]

    def mutate(self, pattern, replacement, count=0):
        text = self.syscfg.read_text(encoding='utf-8')
        new, n = re.subn(pattern, replacement, text, count=count)
        self.assertGreater(n, 0, pattern)
        self.syscfg.write_text(new, encoding='utf-8')

    def items(self, level):
        return {f.item for f in self.findings(level)}

    def test_template_is_consistent(self):
        self.assertEqual(self.findings('error') + self.findings('warning'), [])

    def test_active_high_dead_band_on_active_low_driver(self):
        self.mutate(r'(epwm\d\.epwmDeadband_polarityRED\s*=\s*)"EPWM_DB_POLARITY_ACTIVE_LOW"',
                    r'\1"EPWM_DB_POLARITY_ACTIVE_HIGH"')
        self.assertIn('死区极性', self.items('error'))

    def test_low_side_shunt_sampled_at_period(self):
        self.mutate(r'(epwm6\.epwmEventTrigger_EPWM_SOC_A_triggerSource\s*=\s*)"EPWM_SOC_TBCTR_ZERO"',
                    r'\1"EPWM_SOC_TBCTR_PERIOD"')
        self.assertIn('ADC 采样时刻', self.items('error'))

    def test_adc_triggered_by_other_epwm(self):
        self.mutate(r'ADC_TRIGGER_EPWM6_SOCA', 'ADC_TRIGGER_EPWM1_SOCA', count=1)
        self.assertIn('ADC 触发', self.items('error'))

    def test_qep_counter_range(self):
        self.mutate(r'(eqep2\.positionCounterMax\s*=\s*)9999', r'\g<1>10000')
        self.assertIn('编码器', self.items('error'))

    def test_pwm_frequency_needs_the_real_crystal(self):
        settings = self.project / 'xplt/ctrl_settings.h'
        text = settings.read_text(encoding='utf-8')
        settings.write_text(text.replace('#define CTRL_BOARD_XTAL_FREQ_MHZ', '// #define CTRL_BOARD_XTAL_FREQ_MHZ'),
                            encoding='utf-8')
        self.assertIn('PWM / 中断频率', self.items('warning'))

    def test_udc_scaling_needs_the_bus_base_macro(self):
        peripheral = self.project / 'xplt/xplt.peripheral.c'
        shutil.copy2(TEMPLATE / 'xplt/xplt.peripheral.c', peripheral)
        text = peripheral.read_text(encoding='utf-8')
        peripheral.write_text(text.replace('CTRL_DC_VOLTAGE_SENSITIVITY, CTRL_DCBUS_VOLTAGE_PU_BASE)',
                                           'CTRL_DC_VOLTAGE_SENSITIVITY, CTRL_VOLTAGE_BASE * 1.732f)'), encoding='utf-8')
        settings = self.project / 'xplt/ctrl_settings.h'
        settings.write_text(settings.read_text(encoding='utf-8').replace(
            '#define CTRL_DCBUS_VOLTAGE_PU_BASE', '// #define CTRL_DCBUS_VOLTAGE_PU_BASE'), encoding='utf-8')
        self.assertIn('母线电压基值', self.items('error'))

    def test_internal_reference_is_reported(self):
        text = self.syscfg.read_text(encoding='utf-8')
        self.syscfg.write_text(text.replace('asysctl.analogReferenceVoltage',
                                            'asysctl.analogReference = "INTERNAL";\nasysctl.analogReferenceVoltage'),
                               encoding='utf-8')
        self.assertIn('ADC 基准', self.items('warning'))


class TemplateCopiesTests(unittest.TestCase):
    def test_board_header_copies_are_identical(self):
        self.assertEqual((TEMPLATE / 'xplt/MONKEY_BOARD.h').read_bytes(),
                         (SIMULATE / 'xplt/Driver_Board.h').read_bytes())


if __name__ == '__main__':
    unittest.main()
