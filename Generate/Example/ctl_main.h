#include <xplt.peripheral.h>

//=================================================================================================
// include Necessary control modules

#include <ctl/component/interface/adc_channel.h>
#include <ctl/component/interface/pwm_channel.h>
#include <ctl/component/interface/spwm_modulator.h>

#include <ctl/component/motor_control/interface/encoder.h>
#include <ctl/component/motor_control/basic/mtr_protection.h>
#include <ctl/component/motor_control/basic/vf_generator.h>

#include <ctl/component/motor_control/current_loop/foc_core.h>
#include <ctl/component/motor_control/mechanical_loop/basic_mech_ctrl.h>
#include <ctl/component/motor_control/observer/pmsm_esmo.h>

#include <ctl/framework/cia402_state_machine.h>

#include <core/dev/datalink/pil_core.h>

// Bring-up level, normally set in ctrl_settings.h (included through xplt.peripheral.h):
// 1 voltage open loop with ramp angle, 2 current loop with ramp angle (IF),
// 3 current loop with encoder angle, 4 and above: the generated speed / position controller.
#ifndef BUILD_LEVEL
#define BUILD_LEVEL (4)
#endif // BUILD_LEVEL

#ifndef _FILE_CTL_MAIN_H_
#define _FILE_CTL_MAIN_H_

#ifdef __cplusplus
extern "C"
{
#endif // __cplusplus

//=================================================================================================
// controller modules with extern

extern volatile fast_gt flag_system_running;

extern adc_bias_calibrator_t adc_calibrator;
extern volatile fast_gt flag_enable_adc_calibrator;
extern volatile fast_gt index_adc_calibrator;

// state machine
extern cia402_sm_t cia402_sm;
extern ctl_mtr_protect_t protection;

// modulator: SPWM modulator / SVPWM modulator / NPC modulator
#if defined USING_NPC_MODULATOR
extern npc_modulator_t spwm;
#else
extern spwm_modulator_t spwm;
#endif // USING_NPC_MODULATOR

// controller body: Current controller, Command dispatcher, motion controller
extern mc_foc_core_t mtr_ctrl;
// Start PID Mech Extern
// extern ctl_mech_ctrl_t mech_ctrl;
// End PID Mech Extern

// Start SMC Mech Extern
// extern ctl_smc_mech_ctrl_t smc_ctrl;
// extern int32_t smc_target_revs;
// extern ctrl_gt smc_target_angle_pu;
// extern ctrl_gt smc_vel_ref_pu;
// extern ctrl_gt smc_acc_ref_pu;
// End SMC Mech Extern

// Start LADRC Speed Extern
// extern ctl_ladrc_spd_ctrl_t ladrc_spd_ctrl;
// End LADRC Speed Extern
// Start LADRC Position Extern
// extern ctl_ladrc_pos_ctrl_t ladrc_pos_ctrl;
// End LADRC Position Extern

// Observer: SMO, FO, Speed measurement.
extern ctl_slope_f_pu_controller rg;
extern pos_autoturn_encoder_t pos_enc;
extern spd_calculator_t spd_enc;

#ifdef ENABLE_SMO
extern ctl_pmsm_esmo_init_t smo_init;
extern ctl_pmsm_esmo_t smo;
#endif // ENABLE_SMO

// additional controller: harmonic management

//=================================================================================================
// function prototype
void clear_all_controllers(void);

//=================================================================================================
// controller process

// periodic callback function things.
GMP_STATIC_INLINE void ctl_dispatch(void)
{
    // ADC calibrator routine
    if (flag_enable_adc_calibrator)
    {
        if (index_adc_calibrator == 7)
            ctl_step_adc_calibrator(&adc_calibrator, idc.control_port.value);
        else if (index_adc_calibrator == 6)
            ctl_step_adc_calibrator(&adc_calibrator, udc.control_port.value);
        else if (index_adc_calibrator <= 5 && index_adc_calibrator >= 3)
            ctl_step_adc_calibrator(&adc_calibrator, uuvw.control_port.value.dat[index_adc_calibrator - 3]);
        else if (index_adc_calibrator <= 2)
            ctl_step_adc_calibrator(&adc_calibrator, iuvw.control_port.value.dat[index_adc_calibrator]);
    }

    // normal controller routine
    else
    {
        // ramp generator
        ctl_step_slope_f_pu(&rg);

        // Calculate Motor Speed
        ctl_step_spd_calc(&spd_enc);

        if (flag_system_running)
        {
            // Start Motor Control

            // End Motor Control
        }
        else
        {
            // Output disabled (CiA402 not in OPERATION_ENABLED): hold every controller in reset so
            // nothing winds up while no current can flow. ctl_enable_pwm() clears them again before
            // the output is switched on. The FOC core is still stepped so that the measurement chain
            // runs (values are indicative only: its filters restart every cycle); its voltage output
            // is not applied below.
            clear_all_controllers();
            if (mtr_ctrl.pos_if != NULL)
                ctl_step_foc_core(&mtr_ctrl);
        }

#ifdef ENABLE_SMO
        ctrl_gt udc_for_smo = ctl_mul(CTL_CTRL_CONST_1_OVER_SQRT3, mtr_ctrl.udc);

        ctrl_gt v_alpha = ctl_mul(udc_for_smo, mtr_ctrl.vab0.dat[phase_alpha]);
        ctrl_gt v_beta = ctl_mul(udc_for_smo, mtr_ctrl.vab0.dat[phase_beta]);

#if (PWM_MODULATOR_USING_NEGATIVE_LOGIC == 1)
        ctl_step_pmsm_esmo(
                    // SMO object
                    &smo,
                    // uab
                    v_alpha, v_beta,
                    // iab
                    mtr_ctrl.iab0.dat[phase_alpha], mtr_ctrl.iab0.dat[phase_beta]);
#else
        ctl_step_pmsm_esmo(
                            // SMO object
                            &smo,
                            // uab
                            v_alpha, v_beta,
                            // iab
                            mtr_ctrl.iab0.dat[phase_alpha], mtr_ctrl.iab0.dat[phase_beta]);

#endif


#endif // ENABLE_SMO

#ifdef ENABLE_MOTOR_FAULT_PROTECTION
        // Motor protection. Only evaluated while the output is enabled: with PWM off the measured
        // current is zero, so comparing it with the reference would latch a false "deviation" (and other
        // latched bits would trip the next enable at once).
        if (flag_system_running)
        {
            // The deviation |idq_ref - idq| only means something while the current loop is closed
            // (BUILD_LEVEL 1 runs a voltage open loop). While it is masked, drop any half-counted or
            // latched deviation so that unmasking it later does not trip at once.
            if (mtr_ctrl.flag_enable_current_ctrl)
            {
                protection.error_mask.all &= ~((uint32_t)MTR_PROT_DEVIATION);
            }
            else
            {
                protection.error_mask.all |= MTR_PROT_DEVIATION;
                protection.error_code.bit.deviation = 0;
                protection.cnt_dev = 0;
            }

            // Fast checks (over-voltage, over-current, deviation) and slow ones (under-voltage,
            // over-temperature). All debounce limits are counted in controller periods (see
            // ctl_init_mtr_protect(), e.g. deviation fs/5 = 200 ms, under-voltage fs/10 = 100 ms), so
            // both run here, every ISR.
            if (ctl_step_mtr_protect_fast(&protection) || ctl_dispatch_mtr_protect_slow(&protection))
            {
                cia402_fault_request(&cia402_sm);
            }
        }
#endif // ENABLE_MOTOR_FAULT_PROTECTION

        // mix all output; command zero voltage while the output is disabled
        if (flag_system_running)
        {
            spwm.vab0_out.dat[phase_alpha] = mtr_ctrl.vab0.dat[phase_alpha];
            spwm.vab0_out.dat[phase_beta] = mtr_ctrl.vab0.dat[phase_beta];
            spwm.vab0_out.dat[phase_0] = mtr_ctrl.vab0.dat[phase_0];
        }
        else
        {
            spwm.vab0_out.dat[phase_alpha] = 0;
            spwm.vab0_out.dat[phase_beta] = 0;
            spwm.vab0_out.dat[phase_0] = 0;
        }

        // modulation
#if defined USING_NPC_MODULATOR
        ctl_step_npc_modulator(&spwm);
#else
        ctl_step_svpwm_modulator(&spwm);
#endif // USING_NPC_MODULATOR
    }
}

#ifdef __cplusplus
}
#endif // _cplusplus

#endif // _FILE_CTL_MAIN_H_
