"""LOS-583. Замкнутый контур, запуск из sim через python -m reports.wheel_kids."""

from simlib import ClosedLoopSim, find_sim_host, get_profile


def main():
    binary = find_sim_host()
    if not binary:
        raise SystemExit("Укажите SIM_HOST_BIN")
    print("mu,J,anti_spin,active_ticks,peak_slip,ticks_over_5pct,peak_estimate,mean_throttle")
    for mu in (0.1, 0.9):
        for inertia in (0, 0.00048):
            for enabled in (False, True):
                p = get_profile("fitted_2026_08_02")
                p.tire_mu = mu
                p.wheel_radius_m = 0.04
                p.wheel_inertia_eq_kg_m2 = inertia
                with ClosedLoopSim(binary, params=p, dynamic=True, drive_mode="kids",
                                   kids_anti_spin=enabled, sensor_noise=False) as sim:
                    sim.run(4500, 2, rc_throttle=0, rc_steering=0)
                    samples = []
                    for _ in range(1500):
                        row = sim.step(2, 1, 0)
                        samples.append((row["kids_anti_spin_active"], sim.last_out.slip_ratio,
                                        row["kids_wheel_slip_ratio"], row["throttle"]))
                    active, slip, estimate, throttle = zip(*samples)
                    print(mu, inertia, enabled, int(sum(active)), max(slip),
                          sum(s > 0.05 for s in slip), max(estimate),
                          sum(throttle)/len(throttle), sep=",")


if __name__ == "__main__":
    main()
