# MotorAI F280049C project

[中文说明](README_CN.md)

This is the existing hardware template for `Generate/Example/mcs_pmsm_nt`.
Each candidate contains `src`, `project/simulate` and `project/f280049c`.
Both targets use the candidate's shared `src`, including `paras.generated.h`.
CCS links application files through `PARENT-2-PROJECT_LOC/src` and searches
`../../src` for headers. Parameter updates are used directly on the next hardware
build, without copying parameter files or maintaining another application snapshot.
Candidates have independent control sources and parameters. Older candidates gain
the hardware target when continued. Board bindings, custom motor/board headers,
generated SysConfig C/H files, startup assembly and Flash linker scripts are local.

GMP and C2000Ware stay external. In the candidate's CCS project, configure
GMP-Core-C28x and C2000WARE 5.4.0.00 in Project Properties > General > Products.
The generator uses the GMP product version registered by the selected checkout
when its CCS metadata is present. Set Resource > Linked Resources > Path Variables > GMP_ROOT to the same
GMP checkout. GMP C sources are linked resources; merely adding header paths does
not supply their implementations. The build uses TI C2000 CGT 22.6.2.LTS, EABI and
Flash in both configurations. New candidates retain SysConfig support in both
configurations, with an explicit input script and the C2000Ware SDK manifest.
CCS generates and compiles `Debug/syscfg` or `Release/syscfg` at build time.
The copied root `syscfg` files are excluded from these builds to avoid duplicates.

Import `project/f280049c` into CCS and build the Debug or Release configuration.
Use `target_config/TMS320F280049C_LaunchPad.ccxml` for XDS110 programming of the
resulting `.out` file.
Actual programming requires connected hardware. Keep CCS linked sources in sync
when adding GMP modules; existing hardware projects preserve manual changes.
Open the root `280049C_LaunchPad.syscfg` to edit peripheral setup, then rebuild.
Older candidates regain missing SysConfig editor settings when continued, while
keeping their existing build exclusions and board sources. If their script has
been edited separately, reconcile its peripheral names and bindings before
enabling generation and excluding the copied root `syscfg` sources.
Simulation tuning does not update hardware ADC/PWM mappings, sampling frequency,
motor or board constants, and does not build or flash hardware automatically.
Copy the whole candidate folder to keep its shared `src` available.

## Running on the board

The template targets LAUNCHXL-F280049C (20 MHz crystal, 100 MHz SYSCLK) with the MONKEY
driver board (IR2136, active-low inputs driven directly by EPWM6/5/3 for U/V/W, low-side
shunts on U and V) and the SM060R20B30 motor; it was validated up to the speed loop on
pmsm_test1 / candidate_02 in 2026-11:

- `.syscfg`: external ADC reference (VREFHI tied to 3.3 V), dead band ALC, all ADC SOCs
  triggered by EPWM6 SOCA at TBCTR = 0 (middle of the low-side on-time), eQEP2 QPOSMAX 9999.
  The clock tree labels the crystal 12 MHz; with the 20 MHz crystal the programmed PLL gives
  100 MHz and is left unchanged. Values SysConfig derives from the label (e.g. SCI baud rate)
  are 1.67 times higher in reality.
- Board specifics live in `xplt/MONKEY_BOARD.h` (gate polarity, A/B wiring, amplifier gain
  and polarity).
- Each time a candidate is generated or continued, `Competition/f280049c_consistency.py`
  checks the `.syscfg` against the `xplt` headers (PWM/interrupt frequency, dead-band
  polarity, ADC trigger source and sampling point, ADC/DAC reference, encoder counter range)
  and writes `hw_consistency_report.md` into the project; errors and warnings are printed.
  Existing projects are only reported on, never changed.
- `BUILD_LEVEL` in `xplt/ctrl_settings.h`: 1 voltage open loop (ramp angle), 2 current loop
  (ramp angle, IF), 3 current loop (encoder angle), 4 the generated speed/position
  controller. Controllers run only in CiA402 OPERATION_ENABLED and are cleared, together
  with the protection state, on every enable.
- Current-loop gains are GMP's auto-tuned values times `CUR_KP_SCALE` / `CUR_KI_SCALE` from
  `src/paras.generated.h`; define `CTRL_HW_CUR_KP` / `CTRL_HW_CUR_KI` in `ctrl_settings.h` to
  force absolute values on the board (candidate_02 uses 0.5 / 200).
- For another driver board, generate its header with HardwareConfig and adjust the
  `.syscfg` as the report says.
