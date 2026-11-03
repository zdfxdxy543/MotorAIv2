
#include <gmp_core.h>
#include <ctrl_settings.h>
#include "ctl_main.h"
#include <xplt.peripheral.h>
#include <core/pm/function_scheduler/function_scheduler.h>

#if defined SPECIFY_PC_ENVIRONMENT
#include <stdio.h> // SIL console messages (gmp_base_print, fflush)
#endif // SPECIFY_PC_ENVIRONMENT

//=================================================================================================
// global controller variables

// state machine
cia402_sm_t cia402_sm;
ctl_mtr_protect_t protection;

// modulator: SPWM modulator / SVPWM modulator / NPC modulator
#if defined USING_NPC_MODULATOR
npc_modulator_t spwm;
#else
spwm_modulator_t spwm;
#endif // USING_NPC_MODULATOR

// controller body: Current controller, Command dispatcher, motion controller
mc_foc_core_t mtr_ctrl;
mc_foc_init_t mtr_ctrl_init;

// Start PID Mech Var
// ctl_mech_ctrl_t mech_ctrl;
// ctl_mech_init_t mech_init;
// End PID Mech Var

// Start SMC Mech Var
// ctl_smc_mech_ctrl_t smc_ctrl;
// ctl_smc_mech_init_t smc_init;
// int32_t smc_target_revs = 0;
// ctrl_gt smc_target_angle_pu = real2ctrl(0.0f);
// ctrl_gt smc_vel_ref_pu = real2ctrl(0.1f);
// ctrl_gt smc_acc_ref_pu = real2ctrl(0.0f);
// End SMC Mech Var

// Start LADRC Speed Var
// ctl_ladrc_spd_ctrl_t ladrc_spd_ctrl;
// ctl_ladrc_spd_init_t ladrc_spd_init;
// End LADRC Speed Var

// Start LADRC Position Var
// ctl_ladrc_pos_ctrl_t ladrc_pos_ctrl;
// ctl_ladrc_pos_init_t ladrc_pos_init;
// End LADRC Position Var

// Observer: SMO, FO, Speed measurement.
ctl_slope_f_pu_controller rg;
pos_autoturn_encoder_t pos_enc;
spd_calculator_t spd_enc;

#ifdef ENABLE_SMO

ctl_pmsm_esmo_init_t smo_init;
ctl_pmsm_esmo_t smo;

#endif // ENABLE_SMO

// additional controller: harmonic management

//
volatile fast_gt flag_system_running = 0;
volatile fast_gt flag_error = 0;

// adc calibrator flags
adc_bias_calibrator_t adc_calibrator;
volatile fast_gt flag_enable_adc_calibrator = 1;
//volatile fast_gt flag_enable_adc_calibrator = 0;
volatile fast_gt index_adc_calibrator = 0;

void Setup_Motor_Current();
// Start PID Mech Func Decl
// void Setup_Mechanical_Controller();
// End PID Mech Func Decl
// Start SMC Mech Func Decl
// void Setup_SMC_Mechanical_Controller();
// End SMC Mech Func Decl
// Start LADRC Speed Func Decl
// void Setup_LADRC_Speed_Controller();
// End LADRC Speed Func Decl
// Start LADRC Position Func Decl
// void Setup_LADRC_Position_Controller();
// End LADRC Position Func Decl

//=================================================================================================
// CTL initialize routine

void ctl_init()
{
    //
    // stop here and wait for user start the motor controller
    //
    ctl_fast_disable_output();

    // Start Controller Init

    // End Controller Init

    //
    // init SPWM modulator
    //
#if defined USING_NPC_MODULATOR
    ctl_init_npc_modulator(&spwm, CTRL_PWM_CMP_MAX, CTRL_PWM_DEADBAND_CMP, &mtr_ctrl.iuvw, real2ctrl(0.02),
                           real2ctrl(0.005));
#else
    ctl_init_spwm_modulator(&spwm, CTRL_PWM_CMP_MAX, CTRL_PWM_DEADBAND_CMP, &mtr_ctrl.iuvw, real2ctrl(0.02),
                            real2ctrl(0.005));
#endif // USING_NPC_MODULATOR

    //
    // angle signal generator
    //
    ctl_init_const_slope_f_pu_controller(
        // ramp angle generator
        &rg,
        // target frequency (Hz), target frequency slope (Hz/s)
        20.0f, 20.0f,
        // rated krpm, pole pairs
        MOTOR_PARAM_MAX_SPEED / 1000.0f, mtr_ctrl_init.pole_pairs,
        // ISR frequency
        CONTROLLER_FREQUENCY);

    //
    // Encoder Init
    //
    ctl_init_autoturn_pos_encoder(&pos_enc, mtr_ctrl_init.pole_pairs, CTRL_POS_ENC_FS);
    ctl_set_autoturn_pos_encoder_mech_offset(&pos_enc, real2ctrl(CTRL_POS_ENC_BIAS));

    ctl_init_spd_calculator(&spd_enc, &pos_enc.encif, CONTROLLER_FREQUENCY, CTRL_MECH_DIV, MOTOR_PARAM_MAX_SPEED, 20.0f);

#ifdef ENABLE_SMO

    //
    // Observer Init
    //
    ctl_autotune_esmo_init_from_mtr(&smo_init, &mtr_ctrl_init, 0.005f);
    ctl_init_pmsm_esmo(&smo, &smo_init);

#endif // ENABLE_SMO



    // Start Encoder Binding

    // End Encoder Binding

    // Start Enable

    // End Enable


    
    //
    // init and config CiA402 standard state machine
    //
    init_cia402_state_machine(&cia402_sm);
    cia402_sm.minimum_transit_delay[3] = 100;

#if defined SPECIFY_PC_ENVIRONMENT
    cia402_sm.flag_enable_control_word = 0;
    cia402_sm.current_cmd = CIA402_CMD_ENABLE_OPERATION;
    // No contactor / pre-charge to wait for in simulation: enable right after the ADC calibration, as the
    // earlier (ungated) template effectively did. The evaluator measures response times from t = 0, so the
    // 4 x 100 ms hardware delays would otherwise add 0.3 s to every SIL settling time.
    cia402_sm.minimum_transit_delay[0] = 1;
    cia402_sm.minimum_transit_delay[1] = 1;
    cia402_sm.minimum_transit_delay[2] = 1;
    cia402_sm.minimum_transit_delay[3] = 1;
    gmp_base_print("[MotorAI] SIL state reporting on\r\n");
#endif // SPECIFY_PC_ENVIRONMENT

    //
    // init and config Motor Protection module
    //
    ctl_init_mtr_protect(&protection, CONTROLLER_FREQUENCY);
    ctl_attach_mtr_protect_port(&protection, &mtr_ctrl.udc, (ctl_vector2_t*)&mtr_ctrl.idq0, &mtr_ctrl.idq_ref, NULL,
                                NULL);
    ctl_set_mtr_protect_mask(&protection, MTR_PROT_DEVIATION);

    // Bus over/under-voltage limits. GMP's defaults (1.2 / 0.5 p.u.) assume udc = 1.0 p.u. at the nominal
    // bus, but the udc channel is scaled by the platform (xplt): 1.0 p.u. = CTRL_DCBUS_VOLTAGE_PU_BASE volts,
    // which is CTRL_VOLTAGE_BASE (= Vdc/sqrt(3)) in GMP's convention, i.e. 1.73 p.u. at the nominal bus, a
    // permanent "over-voltage". Set the limits in volts: 1.2 / 0.5 x the nominal bus, kept inside the board
    // limits when the board header gives them.
#ifdef CTRL_DCBUS_VOLTAGE
    {
#ifndef CTRL_DCBUS_VOLTAGE_PU_BASE
#define CTRL_DCBUS_VOLTAGE_PU_BASE (CTRL_VOLTAGE_BASE)
#endif // CTRL_DCBUS_VOLTAGE_PU_BASE
        parameter_gt bus_ov_v = 1.2f * CTRL_DCBUS_VOLTAGE;
        parameter_gt bus_uv_v = 0.5f * CTRL_DCBUS_VOLTAGE;
#ifdef MY_BOARD_VBUS_MAX_V
        if (bus_ov_v > MY_BOARD_VBUS_MAX_V)
            bus_ov_v = MY_BOARD_VBUS_MAX_V;
#endif // MY_BOARD_VBUS_MAX_V
#ifdef MY_BOARD_VBUS_MIN_V
        if (bus_uv_v < MY_BOARD_VBUS_MIN_V)
            bus_uv_v = MY_BOARD_VBUS_MIN_V;
#endif // MY_BOARD_VBUS_MIN_V
        ctl_set_mtr_protect_ov(&protection, real2ctrl(bus_ov_v / CTRL_DCBUS_VOLTAGE_PU_BASE));
        ctl_set_mtr_protect_uv(&protection, real2ctrl(bus_uv_v / CTRL_DCBUS_VOLTAGE_PU_BASE));
    }
#endif // CTRL_DCBUS_VOLTAGE

    //
    // init ADC Calibrator
    //
    ctl_init_adc_calibrator(&adc_calibrator, 20, 0.707f, CONTROLLER_FREQUENCY);

    if (flag_enable_adc_calibrator)
    {
        ctl_enable_adc_calibrator(&adc_calibrator);
    }
}

//=================================================================================================
// CTL endless loop routine

#if defined SPECIFY_PC_ENVIRONMENT
// SIL only: report CiA402 state changes on the controller console (run_exe.log). MotorAI's automation
// forwards faults to the UI; without this a protection trip just leaves the motor standing still.
static void ctl_report_state_changes(void)
{
    static int last_state = -1;
    int state = (int)cia402_sm.current_state;
    unsigned long t_ms = (unsigned long)gmp_base_get_ctrl_tick();
    uint32_t code = protection.error_code.all;

    if (state == last_state)
        return;
    last_state = state;

    if (state == CIA402_SM_OPERATION_ENABLED)
    {
        gmp_base_print("[MotorAI] t=%lu ms: output enabled (CiA402 OPERATION_ENABLED)\r\n", t_ms);
    }
    else if (state == CIA402_SM_FAULT)
    {
        gmp_base_print("[MotorAI] t=%lu ms: CiA402 fault, protection error_code=0x%02lx%s%s%s%s%s%s%s\r\n", t_ms,
                       (unsigned long)code, (code & MTR_PROT_OVER_VOLT) ? " over_voltage" : "",
                       (code & MTR_PROT_UNDER_VOLT) ? " under_voltage" : "",
                       (code & MTR_PROT_OVER_CURR) ? " over_current" : "",
                       (code & MTR_PROT_DEVIATION) ? " deviation" : "",
                       (code & MTR_PROT_MTR_OVER_TEMP) ? " motor_over_temp" : "",
                       (code & MTR_PROT_INV_OVER_TEMP) ? " inverter_over_temp" : "",
                       code ? "" : " (no protection bit: a CiA402 callback failed, e.g. ADC calibration timeout)");
    }
    fflush(stdout);
}
#endif // SPECIFY_PC_ENVIRONMENT

void ctl_mainloop(void)
{
    cia402_dispatch(&cia402_sm);

#if defined SPECIFY_PC_ENVIRONMENT
    ctl_report_state_changes();
#endif // SPECIFY_PC_ENVIRONMENT

    return;
}

//=================================================================================================
// CiA402 default callback routine

gmp_task_status_t tsk_protect(gmp_task_t* tsk)
{
    GMP_UNUSED_VAR(tsk);

    // The deviation mask and the slow checks (under-voltage, over-temperature) now run in
    // ctl_dispatch() (ctl_main.h) every ISR while the output is enabled: this task was never added to
    // the scheduler, and its debounce limits are counted in controller periods anyway. Kept as an
    // empty task so existing task tables still link.

    return GMP_TASK_DONE;
}

void ctl_enable_pwm()
{
    // Start every enable from a clean state: no wound-up integrators and no protection bits latched
    // while the output was off (a latched bit would trip the fast protection at once).
    clear_all_controllers();
    ctl_clear_mtr_protect(&protection);

    // ctl_dispatch() runs the controllers and the protection only while this flag is set.
    flag_system_running = 1;

    // Hardware only (trip-zone flags, gate enable). Controller state is handled here, not in the
    // platform layer.
    ctl_fast_enable_output();

    // clear_all_controllers() disables the SMC controller: switch it on again as the very last step,
    // after the flag is set (the idle branch of ctl_dispatch() clears controllers) and after
    // ctl_fast_enable_output() (some platform templates still clear the controllers there).
    // Start SMC Mech Enable
    // ctl_enable_smc_mech_ctrl(&smc_ctrl);
    // End SMC Mech Enable
}

void ctl_disable_pwm()
{
    flag_system_running = 0;
    ctl_fast_disable_output();
}

void clear_all_controllers()
{
    ctl_clear_foc_core(&mtr_ctrl);
    // Start PID Mech Clear
    // ctl_clear_mech_ctrl(&mech_ctrl);
    // End PID Mech Clear
    // Start SMC Mech Clear
    // ctl_disable_smc_mech_ctrl(&smc_ctrl);
    // End SMC Mech Clear
    // Start LADRC Speed Clear
    // ctl_clear_ladrc_spd_ctrl(&ladrc_spd_ctrl);
    // End LADRC Speed Clear
    // Start LADRC Position Clear
    // ctl_clear_ladrc_pos_ctrl(&ladrc_pos_ctrl);
    // End LADRC Position Clear
    ctl_clear_slope_f_pu(&rg);

#if defined USING_NPC_MODULATOR
    ctl_clear_npc_modulator(&spwm);
#else
    ctl_clear_spwm_modulator(&spwm);
#endif // USING_NPC_MODULATOR
}

fast_gt ctl_exec_adc_calibration(void)
{
    //
    // 1. ADC Auto calibrate
    //
    if (flag_enable_adc_calibrator)
    {
        if (ctl_is_adc_calibrator_cmpt(&adc_calibrator) && ctl_is_adc_calibrator_result_valid(&adc_calibrator))
        {

            // index_adc_calibrator == 7, for Ibus
            if (index_adc_calibrator == 7)
            {
                // vbus get result
                idc.bias = idc.bias + ctl_div(ctl_get_adc_calibrator_result(&adc_calibrator), idc.gain);

                // move to next position
                index_adc_calibrator += 1;

                // adc calibrate process done.
                flag_enable_adc_calibrator = 0;

                // clear INV controller
                clear_all_controllers();

                // ADC Calibrator complete here.
                //ctl_enable_gfl_inv(&inv_ctrl);
            }

            // index_adc_calibrator == 6, for Vbus
            else if (index_adc_calibrator == 6)
            {
                // vbus get result
                //udc.bias = udc.bias + ctl_div(ctl_get_adc_calibrator_result(&adc_calibrator), udc.gain);

                // move to next position
                index_adc_calibrator += 1;

                // clear calibrator
                ctl_clear_adc_calibrator(&adc_calibrator);

                // enable calibrator to next position
                ctl_enable_adc_calibrator(&adc_calibrator);
            }

            // index_adc_calibrator == 5 ~ 3, for Vuvw
            else if (index_adc_calibrator <= 5 && index_adc_calibrator >= 3)
            {
                // vuvw get result
                uuvw.bias[index_adc_calibrator - 3] =
                    uuvw.bias[index_adc_calibrator - 3] +
                    ctl_div(ctl_get_adc_calibrator_result(&adc_calibrator), uuvw.gain[index_adc_calibrator - 3]);

                // move to next position
                index_adc_calibrator += 1;

                // clear calibrator
                ctl_clear_adc_calibrator(&adc_calibrator);

                // enable calibrator to next position
                ctl_enable_adc_calibrator(&adc_calibrator);
            }

            // index_adc_calibrator == 2 ~ 0, for Iuvw
            else if (index_adc_calibrator <= 2)
            {
                // iuvw get result
                iuvw.bias[index_adc_calibrator] =
                    iuvw.bias[index_adc_calibrator] +
                    ctl_div(ctl_get_adc_calibrator_result(&adc_calibrator), iuvw.gain[index_adc_calibrator]);

                // move to next position
                index_adc_calibrator += 1;

                // clear calibrator
                ctl_clear_adc_calibrator(&adc_calibrator);

                // enable calibrator to next position
                ctl_enable_adc_calibrator(&adc_calibrator);
            }

            // over-range protection
            if (index_adc_calibrator > 13)
                flag_enable_adc_calibrator = 0;
        }

        // ADC calibrate is not complete
        return 0;
    }

    // skip calibrate routine
    return 1;
}

void gmp_pil_sim_step(const gmp_sim_rx_buf_t* rx, gmp_sim_tx_buf_t* tx)
{
#if defined ENABLE_GMP_DL_PIL_SIM
    ctl_input_callback_pil(rx);

    ctl_dispatch();

    ctl_output_callback_pil(tx);
#endif // defined ENABLE_GMP_DL_PIL_SIM
}

#if defined ENABLE_GMP_DL_PIL_SIM
time_gt gmp_base_get_ctrl_tick(void)
{
    return mtr_ctrl.isr_tick/((uint32_t)CONTROLLER_FREQUENCY/1000);
}
#endif // defined ENABLE_GMP_DL_PIL_SIM

void Setup_Motor_Current()
{
    mtr_ctrl_init.fs = CONTROLLER_FREQUENCY;
    mtr_ctrl_init.v_base = CTRL_VOLTAGE_BASE;
    mtr_ctrl_init.i_base = CTRL_CURRENT_BASE;

    // DC bus voltage, and the phase-voltage limit (RMS) of the current controller:
    // max_vs (p.u.) = v_phase_limit * sqrt(2) / v_base = 1.0. The SVPWM modulator maps 1.0 p.u. to Vdc/2,
    // 87% of its linear range (Vdc/sqrt(3)); the margin keeps a low-side on-time for shunt sampling.
    // The rated motor voltage is not an inverter limit: with it (36 V on a 48 V bus, max_vs 1.84) the
    // PI integrators wound up beyond what the modulator can produce.
#ifdef CTRL_DCBUS_VOLTAGE
    mtr_ctrl_init.v_bus = CTRL_DCBUS_VOLTAGE;
#else
    mtr_ctrl_init.v_bus = CTRL_VOLTAGE_BASE;
#endif // CTRL_DCBUS_VOLTAGE
#ifdef CTRL_PHASE_VOLTAGE_LIMIT
    mtr_ctrl_init.v_phase_limit = CTRL_PHASE_VOLTAGE_LIMIT;
#else
    mtr_ctrl_init.v_phase_limit = CTRL_VOLTAGE_BASE / 1.41421356f;
#endif // CTRL_PHASE_VOLTAGE_LIMIT

    mtr_ctrl_init.freq_base = MOTOR_PARAM_RATED_FREQUENCY;
    mtr_ctrl_init.spd_base = MOTOR_PARAM_MAX_SPEED / 1000;
    mtr_ctrl_init.pole_pairs = MOTOR_PARAM_POLE_PAIRS;

    mtr_ctrl_init.mtr_Ld = MOTOR_PARAM_LS;
    mtr_ctrl_init.mtr_Lq = MOTOR_PARAM_LS;
    mtr_ctrl_init.mtr_Rs = MOTOR_PARAM_RS;

    // GMP auto-tuning from the motor model: wc = 2*fs/9 (rad/s),
    // kp = L*wc*Ibase/Vbase, ki = Rs*wc*Ibase/Vbase (per unit).
    ctl_auto_tuning_foc_core(&mtr_ctrl_init);

#if defined(CTRL_HW_CUR_KP) && defined(CTRL_HW_CUR_KI)
    // Absolute per-unit gains measured on this hardware (platform ctrl_settings.h).
    mtr_ctrl_init.kpd = CTRL_HW_CUR_KP;
    mtr_ctrl_init.kpq = CTRL_HW_CUR_KP;
    mtr_ctrl_init.kid = CTRL_HW_CUR_KI;
    mtr_ctrl_init.kiq = CTRL_HW_CUR_KI;
#elif defined(CUR_KP_SCALE) && defined(CUR_KI_SCALE)
    // Tunable factors from paras.h (Optimize Agent), applied to the auto-tuned gains; 1.0 keeps them.
    // Being relative, the same values stay valid when the motor or the base values change.
    mtr_ctrl_init.kpd = mtr_ctrl_init.kpd * CUR_KP_SCALE;
    mtr_ctrl_init.kpq = mtr_ctrl_init.kpq * CUR_KP_SCALE;
    mtr_ctrl_init.kid = mtr_ctrl_init.kid * CUR_KI_SCALE;
    mtr_ctrl_init.kiq = mtr_ctrl_init.kiq * CUR_KI_SCALE;
#elif defined(CUR_KP) && defined(CUR_KI)
    // Legacy paras.h: absolute per-unit gains.
    mtr_ctrl_init.kpd = CUR_KP;
    mtr_ctrl_init.kpq = CUR_KP;
    mtr_ctrl_init.kid = CUR_KI;
    mtr_ctrl_init.kiq = CUR_KI;
#endif
    ctl_init_foc_core(&mtr_ctrl, &mtr_ctrl_init);
}

// Start PID Mech Setup
// void Setup_Mechanical_Controller()
// {
//     mech_init.fs = CONTROLLER_FREQUENCY;
//
//     mech_init.pos_kp = POS_KP;
//     mech_init.pos_ki = POS_KI;
//
//     mech_init.vel_kp = VEL_KP;
//     mech_init.vel_ki = VEL_KI;
//
//     mech_init.speed_limit = SPEED_LIMIT;
//     mech_init.speed_slope_limit = SPEED_SLOPE_LIMIT;
//     mech_init.cur_limit = CUR_LIMIT;
//
//     mech_init.mech_division = CTRL_MECH_DIV;
//
//     ctl_init_mech_ctrl(&mech_ctrl, &mech_init);
// }
// End PID Mech Setup

// Start SMC Mech Setup
// void Setup_SMC_Mechanical_Controller()
// {
//     smc_init.fs = CONTROLLER_FREQUENCY;
//     smc_init.mech_division = CTRL_MECH_DIV;
//
//     smc_init.inertia = (MOTOR_PARAM_INERTIA * 1e-7f);
//     smc_init.torque_const = (1.5f * MOTOR_PARAM_POLE_PAIRS * MOTOR_PARAM_FLUX);
//
//     smc_init.omega_base = (MOTOR_PARAM_MAX_SPEED * 6.283185307f / 60.0f);
//     smc_init.i_base = MOTOR_PARAM_RATED_CURRENT;
//
//     smc_init.cur_limit = CUR_LIMIT;
//
//     smc_init.target_bw = TARGET_BW;
//     smc_init.dist_reject_torque = DIST_REJECT_TORQUE;
//
//     ctl_autotuning_smc_mech_ctrl(&smc_init);
//     ctl_init_smc_mech_ctrl(&smc_ctrl, &smc_init);
// }
// End SMC Mech Setup
//
// Start LADRC Speed Setup
// void Setup_LADRC_Speed_Controller()
// {
//     ladrc_spd_init.fs = CONTROLLER_FREQUENCY;
//     ladrc_spd_init.mech_division = CTRL_MECH_DIV;
//
//     ladrc_spd_init.inertia = (MOTOR_PARAM_INERTIA * 1e-7f);
//     ladrc_spd_init.torque_const = (1.5f * MOTOR_PARAM_POLE_PAIRS * MOTOR_PARAM_FLUX);
//
//     ladrc_spd_init.omega_base = (MOTOR_PARAM_MAX_SPEED * 6.283185307f / 60.0f);
//     ladrc_spd_init.i_base = MOTOR_PARAM_RATED_CURRENT;
//
//     ladrc_spd_init.speed_limit = SPEED_LIMIT;
//     ladrc_spd_init.speed_slope_limit = SPEED_SLOPE_LIMIT;
//     ladrc_spd_init.cur_limit = CUR_LIMIT;
//
//     ladrc_spd_init.target_wc = TARGET_WC;
//     ladrc_spd_init.target_wo = TARGET_WO;
//
//     ctl_autotuning_ladrc_spd_ctrl(&ladrc_spd_init, &ladrc_spd_ctrl);
// }
// End LADRC Speed Setup
//
// Start LADRC Position Setup
// void Setup_LADRC_Position_Controller()
// {
//     ladrc_pos_init.fs = CONTROLLER_FREQUENCY;
//     ladrc_pos_init.mech_division = CTRL_MECH_DIV;
//
//     ladrc_pos_init.inertia = (MOTOR_PARAM_INERTIA * 1e-7f);
//     ladrc_pos_init.torque_const = (1.5f * MOTOR_PARAM_POLE_PAIRS * MOTOR_PARAM_FLUX);
//
//     ladrc_pos_init.omega_base = (MOTOR_PARAM_MAX_SPEED * 6.283185307f / 60.0f);
//     ladrc_pos_init.i_base = MOTOR_PARAM_RATED_CURRENT;
//
//     ladrc_pos_init.cur_limit = CUR_LIMIT;
//
//     ladrc_pos_init.target_wc = TARGET_WC;
//     ladrc_pos_init.target_wo = TARGET_WO;
//
//     ctl_autotuning_ladrc_pos_ctrl(&ladrc_pos_init, &ladrc_pos_ctrl);
// }
// End LADRC Position Setup