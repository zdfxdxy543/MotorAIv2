"""Build / controller / simulation problems reach the UI's debug panel.

Run with: python -m unittest tests.test_error_reporting
"""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from Optimize.agent_optimize.agent_core.config import ProjectContext  # noqa: E402
from Optimize.agent_optimize.agent_core.reporting import report_problem, summarize  # noqa: E402
from Optimize.agent_optimize.agent_core.tools.automation import AutomationTools, controller_events  # noqa: E402

FRAME_ERROR = '''Error: start_exe.bat exited before exe launch. returncode=1

[run_exe.log]
[INFO] Running exe at 2026/11/03 15:59:35.72
Hello World!
[INFO] GMP SIL controller is waiting for Simulink over UDP on port 12500.
Cannot establish GMP SIL session: Invalid or unsupported GMP SIL frame header.'''

BUILD_ERROR = '''Error: build_sln.bat failed.

[build.log]
ClCompile:
  ctl_main.c
D:\\x\\src\\ctl_main.c(412,5): error C2065: "CUR_KP_SCALE": undeclared identifier
Build FAILED.'''

FAULT_LOG = '''Hello World!
[MotorAI] SIL state reporting on
[MotorAI] t=403 ms: output enabled (CiA402 OPERATION_ENABLED)
[MotorAI] t=403 ms: CiA402 fault, protection error_code=0x01 over_voltage
[INFO] Simulink session ended explicitly at major step 48000.'''


class SummaryTests(unittest.TestCase):
    def test_summary_picks_the_cause(self):
        self.assertIn('frame header', summarize(FRAME_ERROR))
        self.assertIn('error C2065', summarize(BUILD_ERROR))

    def test_report_lines(self):
        output = io.StringIO()
        with redirect_stdout(output):
            report_problem('error', '编译控制程序失败', BUILD_ERROR, log_paths=[Path('build.log')])
        lines = output.getvalue().splitlines()
        self.assertTrue(lines[0].startswith('[error] 编译控制程序失败：'))
        self.assertTrue(all(line.startswith('[detail] ') for line in lines[1:]))
        self.assertIn('[detail] 日志：build.log', lines)


class ControllerEventTests(unittest.TestCase):
    def test_fault_and_missing_enable(self):
        warning, lines = controller_events(FAULT_LOG)
        self.assertIn('over_voltage', warning)
        self.assertEqual(len(lines), 3)
        warning, _ = controller_events('[MotorAI] SIL state reporting on\n')
        self.assertIn('没有进入运行状态', warning)
        healthy = '[MotorAI] SIL state reporting on\n[MotorAI] t=403 ms: output enabled (CiA402 OPERATION_ENABLED)\n'
        self.assertEqual(controller_events(healthy)[0], None)
        # controllers generated before the marker existed: no conclusion
        self.assertEqual(controller_events('Hello World!\n')[0], None)


class ClosedLoopReportTests(unittest.TestCase):
    def tool(self, root: Path, run_exe_log: str = '') -> AutomationTools:
        (root / 'run_exe.log').write_text(run_exe_log, encoding='utf-8')
        cfg = {'automation': {'run_exe_log': str(root / 'run_exe.log'), 'build_agent_log': str(root / 'build.log'),
                              'simulation_result': str(root / 'processed.json')}}
        return AutomationTools(ProjectContext(root, root / 'agent.json', root, cfg))

    def run_once(self, tool, **results):
        output = io.StringIO()
        with patch.object(tool, 'build_solution', return_value=results.get('build', 'OK: built')), \
             patch.object(tool, 'start_exe', return_value=results.get('start', 'OK: started')), \
             patch.object(tool, 'run_simulation_bat', return_value=results.get('sim', 'OK: simulated')), \
             patch.object(tool, 'wait_for_exe_exit', return_value=results.get('wait', 'OK: exited')), \
             redirect_stdout(output):
            result = tool.run_closed_loop_once()
        return result, output.getvalue()

    def test_failures_are_printed_for_the_ui(self):
        with tempfile.TemporaryDirectory() as temporary:
            tool = self.tool(Path(temporary))
            result, printed = self.run_once(tool, build=BUILD_ERROR)
            self.assertTrue(result.startswith('Error:'))
            self.assertIn('[error] 编译控制程序失败：', printed)
            self.assertIn('error C2065', printed)
            result, printed = self.run_once(tool, start=FRAME_ERROR)
            self.assertIn('[error] 准备仿真或启动控制器失败：', printed)
            self.assertIn('frame header', printed.splitlines()[0])

    def test_controller_fault_after_a_finished_simulation(self):
        with tempfile.TemporaryDirectory() as temporary:
            tool = self.tool(Path(temporary), FAULT_LOG)
            result, printed = self.run_once(tool)
            self.assertTrue(result.startswith('OK:'))
            self.assertIn('[warning] 控制器运行状态：仿真期间控制器进入故障', printed)
            # the language model sees it too, ahead of the long logs
            self.assertLess(result.index('[controller_events]'), result.index('[build_result]'))
            self.assertIn('over_voltage', result)


class RunnerForwardingTests(unittest.TestCase):
    def test_agent_lines_become_ui_lines(self):
        from Competition.competition_runner import ui_lines_for_agent_output
        self.assertEqual(ui_lines_for_agent_output('candidate_01', '[stage] 正在编译控制程序。\n'),
                         ['[progress] candidate_01：正在编译控制程序。'])
        self.assertEqual(ui_lines_for_agent_output('candidate_01', '[error] 闭环仿真失败：timeout\n'),
                         ['[progress] candidate_01：⚠ 错误：闭环仿真失败：timeout'])
        self.assertEqual(ui_lines_for_agent_output('candidate_01', '[warning] 控制器运行状态：x\n'),
                         ['[progress] candidate_01：⚠ 警告：控制器运行状态：x'])
        self.assertEqual(ui_lines_for_agent_output('candidate_01', '[detail] 日志：a.log\n'),
                         ['[detail] candidate_01：日志：a.log'])
        self.assertEqual(ui_lines_for_agent_output('candidate_01', '[tool call] x\n'), [])


if __name__ == '__main__':
    unittest.main()
