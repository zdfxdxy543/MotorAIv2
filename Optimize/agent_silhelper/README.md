# agent_silhelper (local-only v1)

This folder is a clean local-only helper for your first phase:

- Agent, control kernel, and Simulink all run on the same PC.
- Python only does three things:
  1) connect shared MATLAB session,
  2) open and run local .slx model,
  3) collect console/warnings and post-process workspace scope variables.

## 1. Start MATLAB and share engine

In MATLAB command window:

```matlab
matlab.engine.shareEngine
```

## 2. Start your control kernel manually

This helper does not start or manage your kernel process.

## 3. Prepare channel mapping JSON

Use [scope_channel_map.example.json](scope_channel_map.example.json) as template.

Example:

```json
{
  "ScopeData1": ["speed_ref", "speed_fb"],
  "ScopeData2": ["iq_ref", "iq_fb"],
  "ScopeData3": ["torque", "dc_bus_voltage"],
  "ScopeData5": []
}
```

## 4. Quick launch (recommended)

Set model path once in terminal:

```powershell
setx GMP_LOCAL_MODEL_PATH "D:/WorkDocuments/Github/gmp_pro/ctl/suite/mcs_pmsm_nt/project/simulate/MCS_STD_PMSM_MODEL_2022b.slx"
```

Then you can run with a short command:

```powershell
python tools/agent_silhelper/run_local_job.py
```

Or use one-click batch wrapper:

```powershell
tools/agent_silhelper/run_local_quick.bat
```

You can also pass model path directly to the wrapper:

```powershell
tools/agent_silhelper/run_local_quick.bat "D:/path/to/your/model.slx"
```

## 5. Full command (manual)

```powershell
python tools/agent_silhelper/run_local_job.py \
  --model-path "D:/WorkDocuments/Github/gmp_pro/ctl/suite/mcs_pmsm_nt/project/simulate/MCS_STD_PMSM_MODEL_2022b.slx" \
  --scope-map "tools/agent_silhelper/scope_channel_map.example.json" \
  --scope-vars ScopeData1 ScopeData2 ScopeData3 ScopeData5 \
  --output "tools/agent_silhelper/run_result.json"
```

## Output format

Main fields in output JSON:

- status
- diagnostics.error_msg
- diagnostics.matlab_console
- diagnostics.matlab_lastwarn_msg
- diagnostics.matlab_lastwarn_id
- signals.speed_ref / signals.speed_fb / ...
- raw_scopes (original decoded scope object)
- scope_mapping_errors

## Shared MATLAB session vs. separate MATLAB process

`MOTORAI_SIL_MATLAB` (or `automation.sil_matlab_mode` in agent_project.json) selects which MATLAB runs the
prepare and run jobs:

- `auto` (default): use a shared MATLAB session when one is reachable (step 1, `matlab.engine.shareEngine`,
  and MATLAB Engine for Python importable in MotorAI's Python), otherwise MotorAI's own MATLAB (`server`).
- `shared`: require a shared session.
- `server`: MotorAI starts one MATLAB (`motorai_sil_server.m`, queue folder `%TEMP%\motorai_sil_server`)
  the first time a job needs it and sends every later prepare/run job to it, so MATLAB, Simulink and the
  model stay loaded. No MATLAB Engine for Python is needed, so this also works when MotorAI runs on a Python
  the engine does not support (MATLAB R2025b's engine supports Python 3.9-3.12). After the last round
  MotorAI closes the model and this MATLAB; closing it earlier only makes the next job start a new one.
- `batch`: a separate `matlab -batch` per job (cold start and model load every time, MATLAB exits after
  the job). `--batch` on run_local_job.py forces this for one job.

A shared session cannot be stopped by killing the caller's process tree. Each shared run therefore writes a
marker to `%TEMP%\motorai_shared_sil`; when its owner has been killed (task Stop, simulation timeout) the
next job, the UI Stop button and the automation layer send one short UDP datagram to the model's SIL port,
which makes GMP_SIL_Core fail the exchange so the simulation ends at once instead of waiting for GMP's
2000 s established-link timeout.

## One Simulink model per competition project

A new competition project copies the template model once to `<project>/common/simulink/` together with what
the model uses beside itself (`load.csv`, read by its PreLoadFcn; `scope_sources.json`; the model-owned
`network.json` SIL contract; the SIL MEX it builds). Every candidate, round and iteration simulates against
this model: `candidate.json` `simulink_model_path`, `agent_project.json` `automation.sim_model_path` and the
`MODEL_PATH` in each candidate's `run_local_quick.bat` point to it. Existing projects move to it the next time
they are configured (each run or resume). `"shared_simulink_model": false` in the project JSON keeps a model
per candidate.

- In a shared MATLAB session the model stays loaded between jobs. A job only writes changed mask/Scope
  settings, saves and compiles only when something changed, and re-runs the model's PreLoadFcn so an
  edited `load.csv` is used. After the last round (stop condition met or `max_rounds` reached) the runner
  closes the model (`motorai_sil_close.m`); a model with unsaved edits is left open.
- Each controller reads `network.json` from its own working directory (the candidate's simulate folder), so
  the model's contract is copied there (`automation.controller_network_json`) before the controller starts.
  Local connection settings are therefore project-wide.
- Only one controller-and-simulation pair can use the model and its ports at a time. The closed loop holds
  `<model dir>/.motorai_sil.lock` from preparation until the controller has exited, so candidates optimised
  in parallel take turns for the simulation step (the OS releases the lock if a process is killed).

## Notes

- If a scope variable is `timeseries`, `Dataset`, or `struct`, script attempts automatic conversion.
- If one scope contains Nx2 matrix in a single entry, script auto-splits to two channels.
- If semantic names are missing, fallback names use `ScopeName.chN`.
- If the variable is not found in base workspace, the script also checks `out`.
