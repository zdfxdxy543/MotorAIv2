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

“仿真图表”面板（`Generate/ui/panels/result_charts.py`）直接读取本轮的
`iteration_NNN` 归档（读取层 `Generate/ui/core/round_archive.py`，绘制函数
`Generate/ui/panels/result_chart_plots.py`），每完成一次迭代即可显示，不必等本轮写出
`round_feedback.json`。面板可见时每 3 s 检查一次归档，有变化才重绘。四张图（2×2）：

- 速度响应波形（下拉选方案）：“所有 candidate”画各方案本轮最佳那次；单个 candidate
  画本轮每次有波形的迭代，先后由浅到深，最佳加粗，参数已回退的那次为虚线。
  附目标线、±容差带（取 settling_time 的 tolerance_ratio）和
  使能前阴影（`log/build/run_exe.log` 的 `output enabled` 时刻）；发散曲线按目标值截断纵轴。
- 分项指标（跟随波形图的方案）：行为需求中的指标，列为逐次迭代或各方案最佳；格内为
  实测值与得分，要求值取指标的 `good_threshold`；按单项最低分（`stop_conditions.metric_score_min`）
  着色。分数向下取一位小数，避免 79.97 显示成“80 分”。
- 参数调优变化量（下拉选方案，选单个波形方案时自动跟随）：基准为本轮第 1 次迭代的
  `parameters.json`，终值为本轮最佳那次的 `parameters.json`。
- 得分变化：本轮全部方案的逐次总分，空心点为已回退，× 为失败/中断，★ 为最佳，
  虚线为 `stop_conditions.overall_score_min`。

最佳迭代与 `update_summary` 的规则相同（成功评价中分数最高者，并列取最早）。
缺少所选轮次的波形时不拿其他 round 的波形代替。轮次下拉框列出已有
`round_feedback.json` 或已有迭代归档的轮次，提前生成的下一轮策略目录不会列出。
没有 `iteration_NNN` 的旧版工程，每个 candidate 退化为一条“最终”记录
（`log/optimize/`；最后一轮从工作区 `candidates/` 读取），参数变化量用
`round_feedback.json` 的 `final_parameters`（基准为生成初值），得分变化图不显示。

“调优结果”面板的结果摘要同样由本地数据生成（`Generate/ui/core/result_summary.py`），
打开即显示、不调用大模型：取所有轮次中分数最高的一次成功评价（并列取更早者），列出总分与
各停止条件是否满足、各单项（实测值、要求值、得分，单项按 `metric_score_min` 判定达标）及未达标项、
最佳出现在第几轮哪个方案第几次迭代、该次的 `parameters.json`。没有逐次归档时退回
`tuning_result.json` 的 `final_evaluation`。调优 Agent 最后一次发言（`assistant_summary`，英文）放在
可折叠的“Agent 分析”中，展开时才用设置中保存的 API 方案（`motorai_settings.json` 的 `llm`）翻译，
译文按原文 SHA-256 缓存在 `<项目>/log/ui/agent_analysis_zh.json`，原文不变时不再请求。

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
