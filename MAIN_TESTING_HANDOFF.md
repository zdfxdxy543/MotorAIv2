# main_testing 功能迁移说明

日期：2026-11-03。基线：`main` 的 `20d912e`；功能来源：`origin/Developping` 的 `b6cc249`。
两个分支在迁移前分别有 4 和 17 个独有提交。

本分支从 `main` 创建，按功能移植实现，没有合并两条分支的提交历史。
`main` 和 `Developping` 的分支指针保持不变。

## 功能对比与处理

| 功能 | Developping 的实现 | main_testing 的处理 |
| --- | --- | --- |
| 首轮控制方法竞争 | 未指定方法时，按相同设计侧重配对比较 PID/LADRC | 已迁移；用户明确指定 PID、LADRC 或 SMC 时保留该约束 |
| 后续轮次分配 | 保留优胜方案，主要名额继续优化优胜方法，同时保留其他方法的探索名额 | 已迁移；同方法继承参数，避免不同控制器之间直接套用种子 |
| 需求识别与生成 | LADRC 中文原始需求参与判断，减少泛化描述引起的方法误判 | 已迁移；保留 main 支持的 SMC 和未实现 MIT 的过滤 |
| 历史评分 | 改善判断对比历史最佳分，而非上一次失败分 | 已迁移；`best_score_so_far` 包含当前记录的新最高分 |
| 最后一次评估 | 补记没有后续参数修改的最终评估 | 已迁移并补齐提前达标结束路径；记录实际仿真参数和回退后保留参数，防止参数与分数错配、重复追加和失败后沿用旧评估 |
| 大轮执行 | 大轮运行至配置数量，小迭代可因达标提前结束 | 已迁移；一个绑定原工程的 runner 负责所有大轮，保留 main 的暂停、恢复、失败反馈与阶段日志 |
| 跨轮数据隔离 | 备份上一轮后清理活动目录中的历史评分文件 | 已迁移；恢复中断轮次时保留记录，清理失败时显式报错 |
| 运行中查看历史工程 | 任务回调绑定发起工程，切换浏览不改变任务归属 | 已迁移并与可取消线程兼容；后台指标计算仍在工作线程，禁止删除正在运行任务所属的工程 |
| 全局最优报告 | 比较当前轮与历史轮的最高分 | 已迁移；报告和“打开最优方案”使用同一结果路径，避免显示历史赢家却打开当前轮 |
| 最优方案硬件工程 | 曾引入额外硬件模板目录 | 使用 main 现有的每个 candidate 下 `project/f280049c`；新运行归档历史轮时保留独立 CCS 工程及其对应 `src` |
| 对话体验 | 打字动画、意图确认卡片状态持久化 | 已迁移；读取历史不重新执行已确认操作，切换对话时停止旧动画 |
| 界面入口 | 项目文件夹、硬件设计入口，GMP 路径设置对话框 | 已迁移；保留 main 的停止按钮、等待旋转图标和历史工程删除 |
| 新建工程默认值 | 2 个候选、2 个大轮、每候选每轮最多 4 次调优 | 已迁移；已有工程配置不重写 |
| 控制参数默认值 | PID 模板 `VEL_KI=10`，LADRC 模板 `VEL_KI=1` | 已迁移；保留 main 的 `CUR_KP_SCALE/CUR_KI_SCALE`、白名单与硬件绝对增益覆盖 |

主要来源提交：`023e371`、`3fd53a5`、`b658910`、`578ef01`、`39f1fe5`、
`58f4d3f`、`39e0d7e`、`e9ece2e`、`ecffe2a`、`0852db6`、`f05dd21`、
`8e3c7ce`、`51b5158`、`97611a9`。`b6cc249` 的文档功能说明以本文件整合。

## 保留 main 的兼容性

- F280049C 模板仍为 `Generate/Example/mcs_pmsm_nt/project/f280049c`。
  不增加 `Generate/Example/f280049c` 或 `f280049c_TIBoard_motorai` 的重复模板。
- 保留新版 GMP 接口、SIL 会话协议、CCS/SysConfig 修复、硬件一致性检查、
  BUILD_LEVEL 分级、运行状态门控、SMC 使能及电流环相对增益实现。
- 本次未替换 Simulink 模型和板级参数；实际 20 kHz PWM、ADC、电机与编码器配置沿用 main。
  `Output/pmsm_test1` 等已有实物工程未改写。
- 不迁移 Developping 中的 Debug/Release、二进制文件、Simulink 缓存、
  本机路径配置、`.claude/settings.local.json` 和 UI 历史记录。
  `.codegraph`、`Generate/ui/history.json` 继续按 main 的规则忽略。
- 旧历史目录不自动补建硬件工程；完整的历史 CCS 快照由新运行的轮次切换生成。

## 关键实现位置

- `Competition/competition_workspace.py`、`next_round_strategy.py`：确定性方法分配和参数继承约束。
- `Competition/competition_runner.py`：轮次上限、跨轮隔离、源码和硬件归档、暂停恢复。
- `Generate/ui/ui_main.py`、`panels/main_program.py`、`panels/requirement.py`：后台任务归属、回调、界面入口。
- `Generate/ui/panels/tuning_result.py`：历史最优结果与目录选择。
- `Optimize/agent_optimize/agent_core/parameters/parameter_history.py`：历史最佳比较。
- `Optimize/agent_optimize/agent_core/tools/optimization.py`、`app.py`：实际评估参数快照与最终记录。

## 验证

Python 测试使用项目 `.venv/Scripts/python.exe`，在独立的 `Output/main_testing_migration`
目录中设置 `TEMP/TMP`、`MPLCONFIGDIR`，Qt 使用 `QT_QPA_PLATFORM=offscreen`。
停止测试只操作它自己启动的本机 HTTP 服务和测试进程。

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p 'test_*.py' -v
.venv/Scripts/python.exe -m unittest discover -s Competition -p 'test_*.py' -v
```

本机验证产物保存在 `Output/main_testing_migration`，不提交运行日志、构建产物或测试工程。

验证结果：

- `tests`：79 项，78 项通过，1 项跳过。跳过的是依赖 GCC 的 SIL C 编译检查，
  当前环境没有满足该测试条件的 GCC；不将它计为通过。
- `Competition`：16 项全部通过。两组共 95 项，94 项通过、1 项跳过。
- 新增集成测试覆盖跨轮 CCS 归档、历史最高分、回退前参数快照、最终记录去重、
  全局最优目录、跨工程回调和完成记录、指标计算线程、确认卡片恢复、聊天动画。
  既有暂停/恢复、运行日志、硬件模板与生成代码检查保持通过。
- 使用 TI C2000 编译器 `22.6.2.LTS`，对速度 PID、位置 PID、SMC、速度 LADRC、
  位置 LADRC、电流开环爬坡 6 种生成配置，分别按 `BUILD_LEVEL=1..4` 编译
  `ctl_main.c`：24/24 通过。该检查验证 C2000 编译兼容性，不替代 SIL 的运行验证。
- 独立生成的速度 LADRC F280049C 工程，经 CCS 12.8.1 成功导入隔离工作区，
  完成 Debug 配置的 SysConfig、全工程编译及链接：`0 out of 1 projects have errors`。
  链接器仍提示默认 `.sysmem` 大小和 `code_start` 入口；未出现构建错误。
- Qt 离屏主窗口创建与新增菜单/工具栏入口检查通过；不将离屏截图当作完整视觉验收。
- `git diff --check` 通过。

构建证据：`native/ccs_import.log`、`native/ccs_build.log`、
`native/matrix_results.json`；测试证据：`tests_main.log`、`tests_competition.log`，
均相对于上述本机验证目录。

提交范围仅包含功能代码、相关测试及说明文档。验证期间工作区另外出现的
`Generate/Example/mcs_pmsm_nt/project/simulate/network.json` 修改和
`MCS_STD_PMSM_MODEL.slxc`、`slprj/` 缓存保持原样，不计入本次迁移提交。

本次验证不包含真实 LLM 调优、MATLAB 闭环性能对比或硬件烧写；没有改变已有实物验证结论。
历史“最高分”表示已保存评估的最高分，不等价于全部单项指标均达标。
