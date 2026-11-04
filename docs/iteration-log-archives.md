# 参数迭代日志归档

编译、启动控制器、仿真和评价仍使用原有 `candidates/candidate_XX/log/optimize/`
工作目录及脚本。新增的目录是证据副本，不是执行目录；不从归档目录运行脚本。

```text
rounds/round_01/
├─ round_feedback.json
└─ candidates/candidate_01/
   ├─ candidate_summary.json
   ├─ candidate.json
   ├─ tuning_result.json
   ├─ optimization_history.jsonl
   ├─ candidate_evidence.json
   ├─ run_optimize_stdout.txt
   ├─ run_optimize_stderr.txt
   ├─ generation/                      # 生成阶段日志、manifest，以及初始 src 副本
   ├─ src/                             # candidate 最终保留的源码和参数
   ├─ project/                         # 如有 F280049C 工程，保留可独立打开的工程
   ├─ iteration_001/
   │  ├─ iteration.json
   │  ├─ parameters.json
   │  ├─ paras.generated.h
   │  └─ log/
   │     ├─ candidate.json
   │     ├─ agent_project.json
   │     ├─ evaluation_config.json
   │     ├─ evaluation_result.json
   │     ├─ evaluation_summary.txt
   │     ├─ tuning_context.json
   │     ├─ parameter_update.json
   │     ├─ agent_turn.json
   │     ├─ agent_decision.json
   │     ├─ iteration_stdout.txt
   │     ├─ iteration_stderr.txt
   │     ├─ workspace_state.json
   │     ├─ build/
   │     │  ├─ build.log
   │     │  └─ run_exe.log
   │     └─ simulation/
   │        ├─ processed.json
   │        ├─ raw.json
   │        └─ scope_channel_map.json
   └─ iteration_002/
      └─ ...
```

文件按实际产出保存。例如编译失败没有波形，最后一次迭代没有参数更新时，
不会生成 `parameter_update.json`。归档排除 `.bat`、`.cmd` 和编译二进制文件。
candidate 归档下面没有额外的 `log/` 或 `iterations/` 层。

## 保存时机及编号

- 生成阶段结束后，将生成日志放进本轮的 `generation/`。
- 每次调用 `run_one_tuning_iteration`，先预留新的 `iteration_XXX` 编号，
  记录输入参数、参数头文件和评价配置。
- 编译、仿真、评价仍写入工作目录。在评价结束、参数回退之前复制本次结果；
  工具结束时补存日志、状态和回退信息。随后保存 Agent 本轮对话、决策和参数更新。
- 只复制本次新增或更新的输出，不把上次残留的波形或评分放进失败迭代。
  `workspace_state.json` 保存执行前的文件时间和大小，用于识别本次输出。
- 失败也占一个编号。暂停后重试或同一 turn 内再次执行仿真会分配新编号，
  不覆盖之前的目录；`iteration.json.turn` 对应外层 Agent 的 turn 编号。
- 暂停完成或下次恢复时，先保存被强制中止的执行所留下的部分日志，标记为
  `interrupted`，然后才允许新执行覆盖工作文件。
- candidate 运行结束时补齐汇总、累计控制台日志、参数历史和最终源码。
  最新 round 已经有自己的归档，不需要等待下一轮开始。

`candidate_summary.json` 中的 `best_iteration_id`、`best_score` 指向本 candidate
内成功完成评价的最佳迭代；`iterations_completed` 是原工作流完成的 turn 数，
`iterations_recorded` 是实际执行尝试数，`evaluations_completed` 是成功评价数。
`iterations_failed` 统计失败及中断的执行尝试。

历史记录中的 `processed_snapshot` 保持可解析。工作区历史用于恢复最佳结果；
归档后的历史将引用转换为相对 candidate 归档目录的路径。
恢复最佳结果只覆盖工作区结果文件，不改变任何已归档的迭代波形。

## 读取及兼容

图表通过本轮 `candidate_summary.json` 读取最佳迭代的 processed，仍按 candidate
叠加显示。此次没有添加逐 turn 波形选择界面。
缺少所选轮次的波形时不再拿其他 round 的波形代替。
轮次下拉框只列出已有 `round_feedback.json` 的轮次，提前生成的下一轮策略目录
不会被误认为已完成的轮次。结果页兼容新的 candidate 根目录汇总文件和旧路径。

继续旧版本工作区时，进入下一轮前可以将已有的 waveform-only 副本转入三级目录，
并标注 `legacy_partial`。旧版本没有保存的原始波形、参数或日志无法补回。
已有旧 round 归档仍可读取，不批量改写用户的历史工程。

## 验证范围

`tests/test_iteration_archive.py` 覆盖逐次参数/processed/raw 对应关系、退化结果保留、
失败日志与旧输出隔离、中断恢复、跨轮编号、脚本排除、历史路径及 headless 最佳结果恢复。
验证使用临时目录和模拟的编译/仿真/评价，不调用真实 LLM、MATLAB 或远程 worker。

本次归档、读取、最佳结果恢复、调优进度、暂停续跑及 Competition 的选定回归共
72 项通过，`git diff --check` 通过。另两项既有环境相关检查首次运行未通过，
没有计入这 72 项：本机 GMP 缺少 `tools/facilities_generator/src_mgr/framework_registry.py`，
以及 Windows 进程树终止检查失败并在清理时超时。
