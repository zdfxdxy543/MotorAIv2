
#ifndef _FILE_CTRL_SETTINGS_H_
#define _FILE_CTRL_SETTINGS_H_

//=================================================================================================
// Incremental Debug Options

// BUILD_LEVEL 1: hardware validate, VF, voltage open loop
// BUILD_LEVEL 2: IF, current close loop
// BUILD_LEVEL 3: current loop with actual angle
// BUILD_LEVEL 4: speed loop
// BUILD_LEVEL 5: position loop
// BUILD_LEVEL 6: communication mode
#define BUILD_LEVEL (4)

//=================================================================================================
// Controller basic parameters

// Startup Delay, ms
#define CTRL_STARTUP_DELAY (100)

// Controller Frequency
#define CONTROLLER_FREQUENCY (20e3)

// Crystal fitted on the controller board (LAUNCHXL-F280049C: 20 MHz). 280049C_LaunchPad.syscfg labels the
// crystal 12 MHz but programs X1_XTAL x 10 / 2, so SYSCLK is 100 MHz with this crystal and the EPWM
// period (2500, up-down count) gives CONTROLLER_FREQUENCY. Not used by the firmware: only the project
// generator's consistency check reads it. The clock configuration itself is left unchanged.
#define CTRL_BOARD_XTAL_FREQ_MHZ (20)

// PWM depth
#define CTRL_PWM_CMP_MAX (2500 - 1)

// PWM dead band
#define CTRL_PWM_DEADBAND_CMP (100)

// System tick
#define DSP_C2000_DSP_TIME_DIV (100000 / CTRL_PWM_CMP_MAX / 2)

// ADC Voltage Reference
#define CTRL_ADC_VOLTAGE_REF (3.3f)

//=================================================================================================
// Hardware parameters

#define BOOSTXL_3PHGANINV_IS_DEFAULT_PARAM

// invoke motor parameters
#include <ctl/component/hardware_preset/pmsm_motor/SM060R20B30MNAD.h>

// invoke motor controller parameters
#include <MONKEY_BOARD.h>

///////////////////////////////////////////////////////////
// Encoder Properties

// Encoder Full scale
#define CTRL_POS_ENC_FS (10000)

// Encoder Bias
//#define CTRL_POS_ENC_BIAS (0.0614f)
#define CTRL_POS_ENC_BIAS ((0.0f))
// Speed & Position division
#define CTRL_MECH_DIV (5)


///////////////////////////////////////////////////////////
// Controller Base value

// DC bus voltage
#define CTRL_DCBUS_VOLTAGE (48.0f)

// phase voltage base, SVPWM modulation
//#define CTRL_VOLTAGE_BASE (CTRL_DCBUS_VOLTAGE / 1.73205081f)
#define CTRL_VOLTAGE_BASE (CTRL_DCBUS_VOLTAGE / 1.73205081f)

// voltage base, SPWM modulation
//#define CTRL_VOLTAGE_BASE (CTRL_DCBUS_VOLTAGE / 2.0f)

// Current base, 10 A
#define CTRL_CURRENT_BASE (10.0f)

///////////////////////////////////////////////////////////
// inverter side sensor

// Current sensor sensitivity, TMCS1133A2B, V/A
#define CTRL_INVERTER_CURRENT_SENSITIVITY (MY_BOARD_PH_SHUNT_RESISTANCE_OHM * MY_BOARD_PH_CSA_GAIN_V_V)

// Current sensor bias, V
#define CTRL_INVERTER_CURRENT_BIAS (MY_BOARD_PH_CSA_BIAS_V)

// Current sensor polarity, taken from the board header.
// 1: the amplifier output falls with positive phase current; xplt.ctl_interface.h then mirrors the raw
//    codes (4095 - code) so that iuvw keeps the "positive = into the motor" convention.
#ifdef MY_BOARD_PH_CSA_INVERTING
#define CTRL_INVERTER_CURRENT_INVERT (MY_BOARD_PH_CSA_INVERTING)
#else
#define CTRL_INVERTER_CURRENT_INVERT (0)
#endif // MY_BOARD_PH_CSA_INVERTING

// Voltage sensor sensitivity, V/V
#define CTRL_INVERTER_VOLTAGE_SENSITIVITY (MY_BOARD_PH_VOLTAGE_SENSE_GAIN)

// Voltage sensor bias, V
#define CTRL_INVERTER_VOLTAGE_BIAS (MY_BOARD_PH_VOLTAGE_SENSE_BIAS_V)

///////////////////////////////////////////////////////////
// DC Bus side sensor

// Current sensor sensitivity, V/A
#define CTRL_DC_CURRENT_SENSITIVITY (MY_BOARD_DCBUS_CURRENT_SENSE_GAIN)

// Current sensor bias, V
#define CTRL_DC_CURRENT_BIAS (MY_BOARD_DCBUS_CURRENT_SENSE_BIAS_V)

// Voltage sensor sensitivity, maximum 120V, V/V
#define CTRL_DC_VOLTAGE_SENSITIVITY (MY_BOARD_DCBUS_VOLTAGE_SENSE_GAIN)

// DC bus voltage that the udc channel reads as 1.0 p.u. (used by xplt.peripheral and by the bus
// over/under-voltage limits in ctl_main.c). GMP's convention is CTRL_VOLTAGE_BASE.
#define CTRL_DCBUS_VOLTAGE_PU_BASE (CTRL_VOLTAGE_BASE * 1.732f)

// Voltage sensor bias, V
#define CTRL_DC_VOLTAGE_BIAS (MY_BOARD_DCBUS_VOLTAGE_SENSE_BIAS_V)

//=================================================================================================
// Controller Settings

// Use discrete PID controller
// Discrete controller may bring more smooth response.
//#define PMSM_CTRL_USING_DISCRETE_CTRL

// Enable Discrete PID controller anti-saturation algorithm
#define _USE_DEBUG_DISCRETE_PID

// Enable ADC Calibrate
#define SPECIFY_ENABLE_ADC_CALIBRATE

// Using negative modulator logic
#define PWM_MODULATOR_USING_NEGATIVE_LOGIC (1)

// Using three level modulator or two level modulator
//#define USING_NPC_MODULATOR

// ADC Calibrate time ms
#define TIMEOUT_ADC_CALIB_MS 10000

// Motor Current Sample phases
#define MC_CURRENT_SAMPLE_PHASE_MODE (2)

// Enable Motor Fault protection
#define ENABLE_MOTOR_FAULT_PROTECTION

// Enable SMO
#define ENABLE_SMO

// Enable PIL simulation function
// This macro will disable all the controller output.
//#define ENBALE_GMP_DL_PIL_SIM

// Enable Cia402 Debug Information
//#define GMP_CTL_FM_CONFIG_ENABLE_DEBUG_INFO

//=================================================================================================
// Current-loop gains on this platform
//
// By default ctl_main.c uses GMP's auto-tuned current PI (bandwidth fs / (9*pi), from MOTOR_PARAM_LS /
// MOTOR_PARAM_RS) multiplied by the CUR_KP_SCALE / CUR_KI_SCALE factors in src/paras.generated.h, the
// same as the simulation:
//   KP = L * wc * CTRL_CURRENT_BASE / CTRL_VOLTAGE_BASE,  KI = R * wc * CTRL_CURRENT_BASE / CTRL_VOLTAGE_BASE,
//   wc = 2 * fs / 9 rad/s. SM060R20B30 at 20 kHz, 48 V, 10 A base: KP 0.72, KI 265.
// To force absolute p.u. gains on the board (e.g. during bring-up), define both macros.
// pmsm_test1 / candidate_02 ran on the MONKEY board with 0.5 / 200.
//#define CTRL_HW_CUR_KP (0.5f)
//#define CTRL_HW_CUR_KI (200.0f)

//=================================================================================================
// Board peripheral mapping

// Launchpad Board Pin Mapping

// QEP encoder channel
#define EQEP_Encoder_BASE EQEP2_J13_BASE

// System LED
#define SYSTEM_LED     LED_R
#define CONTROLLER_LED LED_G

// PWM Channels
#define PHASE_U_BASE EPWM_J4_PHASE_U_BASE
#define PHASE_V_BASE EPWM_J4_PHASE_V_BASE
#define PHASE_W_BASE EPWM_J4_PHASE_W_BASE

// PWM Enable
#define PWM_ENABLE_PORT ENABLE_GATE
#define PWM_RESET_PORT  RESET_GATE

// DC Bus Voltage & Current
#define INV_VBUS J3_VDC
#define INV_IBUS

#define INV_VBUS_RESULT_BASE J3_VDC_RESULT_BASE
#define INV_IBUS_RESULT_BASE

// Inverter side Voltage & Current
#define INV_IU J3_IU
#define INV_IV J3_IV
#define INV_IW J3_IW

#define INV_IU_RESULT_BASE J3_IU_RESULT_BASE
#define INV_IV_RESULT_BASE J3_IV_RESULT_BASE
#define INV_IW_RESULT_BASE J3_IW_RESULT_BASE

#define INV_UU J3_VU
#define INV_UV J3_VV
#define INV_UW J3_VW

#define INV_UU_RESULT_BASE J3_VU_RESULT_BASE
#define INV_UV_RESULT_BASE J3_VV_RESULT_BASE
#define INV_UW_RESULT_BASE J3_VW_RESULT_BASE

#endif // _FILE_CTRL_SETTINGS_H_
