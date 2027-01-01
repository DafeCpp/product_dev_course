"""LOS-588. python -m reports.imu_timing с собранным sim_host."""

import csv
from pathlib import Path
from statistics import mean

from simlib import ClosedLoopSim, ImuTiming, find_sim_host


def run(host, hz, delay, jitter):
    timing = ImuTiming(period_us=1_000_000//hz, delay_us=delay, jitter_us=jitter, seed=7)
    with ClosedLoopSim(host, imu_timing=timing, sensor_noise=False, dynamic=True) as sim:
        sim.wait_boot_calibration()
        readings = []
        for _ in range(500):
            sim.step(2, 0.5, 0.2)
            readings.append(sim.imu.last_read)
    ages = [r.read_us-r.measured_us for r in readings]
    return dict(imu_hz=hz, delay_us=delay, jitter_us=jitter,
                fresh=sum(r.fresh for r in readings), mean_age_us=mean(ages),
                min_age_us=min(ages), max_age_us=max(ages))


if __name__ == "__main__":
    host = find_sim_host()
    if not host:
        raise SystemExit("Соберите sim_host и задайте SIM_HOST_BIN")
    rows = [run(host, hz, delay, jitter) for hz in (100, 500, 1000)
            for delay, jitter in ((0, 0), (1500, 0), (1500, 750))]
    with Path(__file__).with_name("los-588.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
