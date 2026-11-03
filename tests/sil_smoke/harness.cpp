// Native SIL smoke test: generated controller + simulate xplt + GMP sources, closed through a simple
// average-model inverter and PMSM (no Simulink). Mimics the MCS_STD_PMSM_MODEL sensor scaling
// (5 mOhm shunt, CSA gain 11, 1.65 V bias, DC-bus divider 1/44, 3.3 V ADC, 12 bit).
// Usage: sim [t_end_s]; prints state changes and a final "RESULT ..." line.
#include <gmp_core.h>
#include <cmath>
#include <cstdio>
#include <cstring>
#include "ctl_main.h"

extern "C"
{
gmp_pc_simulink_rx_buffer_t simulink_rx_buffer;
gmp_pc_simulink_tx_buffer_t simulink_tx_buffer;
}
void csp_sl_enable_output(void) { simulink_tx_buffer.enable = 1; }
void csp_sl_disable_output(void) { simulink_tx_buffer.enable = 0; }
double csp_sl_get_panel_input(fast_gt channel) { return channel <= 3 ? simulink_rx_buffer.panel[channel] : 0.0; }
time_gt gmp_port_system_tick(void) { return (time_gt)(simulink_rx_buffer.time * GMP_BASE_TIME_TICK_RESOLUTION); }
time_gt gmp_base_get_system_tick(void) { return (time_gt)(simulink_rx_buffer.time * SPECIFY_SYSTEM_TICK_FREQUENCY); }
void gmp_csp_startup(void) {}
void gmp_csp_post_process(void) {}
void gmp_csp_exit(void) {}
void gmp_csp_loop(void) {}
void gmp_csp_stuck_routine(void) { std::puts("STUCK"); }
void gmp_csp_not_implement(void) {}

static double clampd(double x, double lo, double hi) { return x < lo ? lo : (x > hi ? hi : x); }

int main(int argc, char** argv)
{
    const double t_end = argc > 1 ? atof(argv[1]) : 2.4;
    const double Ts = 1.0 / CONTROLLER_FREQUENCY;
    const double Vdc = 48.0, Rs = 0.165, Ls = 0.45e-3, P = 4;
    const double psi = 60.0 / (std::sqrt(3.0) * 2 * M_PI * P * MOTOR_PARAM_KV) * std::sqrt(2.0); // approx
    const double J = 497e-7 + 5e-5, B = 755e-6;
    const double R_sh = 0.005, G = 11.0, Vref = 3.3, Vb = 1.65, sim_vdc_gain = 1.0 / 44.0;
    double id = 0, iq = 0, w_m = 0, th_m = 0, t = 0;
    double load = 0;

    gmp_base_prepare();
    gmp_base_activate();

    int last_state = -1; double last_flag = -1; uint32_t last_err = 0xFFFFFFFF;
    long steps = (long)(t_end / Ts);
    for (long k = 0; k < steps; ++k)
    {
        // ---- plant (average inverter model) ----
        double th_e = th_m * P;
        double va = 0, vb = 0, vc = 0;
        if (simulink_tx_buffer.enable > 0.5)
        {
            double d[3];
            for (int i = 0; i < 3; ++i)
            {
                double duty = (double)simulink_tx_buffer.pwm_cmp[i] / (double)CTRL_PWM_CMP_MAX;
#if PWM_MODULATOR_USING_NEGATIVE_LOGIC == 1
                duty = 1.0 - duty;
#endif
                d[i] = clampd(duty, 0, 1) * Vdc;
            }
            double vn = (d[0] + d[1] + d[2]) / 3.0;
            va = d[0] - vn; vb = d[1] - vn; vc = d[2] - vn;
        }
        double valpha = (2.0 / 3.0) * (va - 0.5 * vb - 0.5 * vc);
        double vbeta = (2.0 / 3.0) * (std::sqrt(3.0) / 2.0) * (vb - vc);
        double vd = valpha * std::cos(th_e) + vbeta * std::sin(th_e);
        double vq = -valpha * std::sin(th_e) + vbeta * std::cos(th_e);
        const int sub = 20;
        for (int s = 0; s < sub; ++s)
        {
            double h = Ts / sub, we = w_m * P;
            if (simulink_tx_buffer.enable > 0.5)
            {
                double did = (vd - Rs * id + we * Ls * iq) / Ls;
                double diq = (vq - Rs * iq - we * Ls * id - we * psi) / Ls;
                id += did * h; iq += diq * h;
            }
            else { id = 0; iq = 0; }
            double Te = 1.5 * P * psi * iq;
            double dw = (Te - B * w_m - load) / J;
            w_m += dw * h; th_m += w_m * h;
        }
        t += Ts;
        // ---- sensors ----
        th_e = th_m * P;
        double ia = id * std::cos(th_e) - iq * std::sin(th_e);
        double ib = id * std::cos(th_e - 2 * M_PI / 3) - iq * std::sin(th_e - 2 * M_PI / 3);
        double ic = -ia - ib;
        auto code = [&](double v) { return (uint32_t)clampd(std::lround(v / Vref * 4096.0), 0, 4095); };
        simulink_rx_buffer.time = t;
        simulink_rx_buffer.adc_result[0] = code(Vdc * sim_vdc_gain);
        simulink_rx_buffer.adc_result[1] = code(0); simulink_rx_buffer.adc_result[2] = code(0); simulink_rx_buffer.adc_result[3] = code(0);
        simulink_rx_buffer.adc_result[4] = code(Vb + ia * R_sh * G);
        simulink_rx_buffer.adc_result[5] = code(Vb + ib * R_sh * G);
        simulink_rx_buffer.adc_result[6] = code(Vb + ic * R_sh * G);
        double rev = th_m / (2 * M_PI);
        double frac = rev - std::floor(rev);
        simulink_rx_buffer.digital[0] = (int32_t)(frac * CTRL_POS_ENC_FS);
        simulink_rx_buffer.digital[1] = (int32_t)std::floor(rev);

        // ---- controller ISR + background loop ----
        gmp_base_ctl_step();
        mainloop();
        ctl_mainloop();

        int st = (int)cia402_sm.current_state;
        if (st != last_state || flag_system_running != last_flag || protection.error_code.all != last_err || k % 2000 == 0)
        {
            std::printf("t=%.4f state=%d run=%d en=%.0f err=0x%02x mask=0x%02x udc=%.3f idq=(%.3f,%.3f) iq_ref=%.3f w=%.2f rad/s cal=%d\n",
                        t, st, (int)flag_system_running, simulink_tx_buffer.enable, (unsigned)protection.error_code.all,
                        (unsigned)protection.error_mask.all, (double)mtr_ctrl.udc, (double)mtr_ctrl.idq0.dat[0],
                        (double)mtr_ctrl.idq0.dat[1], (double)mtr_ctrl.idq_ref.dat[1], w_m, (int)flag_enable_adc_calibrator);
            last_state = st; last_flag = flag_system_running; last_err = protection.error_code.all;
        }
    }
    std::printf("RESULT state=%d run=%d err=0x%02x w=%.3f\n", (int)cia402_sm.current_state, (int)flag_system_running,
                (unsigned)protection.error_code.all, w_m);
    return 0;
}

ec_gt gmp_hal_gpio_write(gpio_halt hgpio, fast_gt level) { (void)hgpio; (void)level; return 0; }
