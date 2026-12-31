"""LOS-581. Запуск из firmware/sim: python -m reports.load_transfer."""

import csv
import math
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from simlib import SimParams, VehicleModel
from simlib.vehicle_model import _KINEMATIC_MAX_SPEED

ROOT = Path(__file__).parent
DRIVES = {"FWD": 1.0, "RWD": 0.0, "AWD": 0.5}
CASES = {"flat": (0, 0), "up": (10, 0), "down": (-10, 0),
         "left": (0, 0.35), "right": (0, -0.35)}
LABELS = ["Fx, Н", "Nf, Н", "Nr, Н", "Fy max F, Н", "Fy max R, Н",
          "Slip ratio", "r, рад/с"]


def run(share, height, case, ms):
    grade, steer = CASES[case]
    p = SimParams(tire_mu=0.8, drive_front_share=share, com_height_m=height)
    m = VehicleModel(p, dynamic=True, slope_deg=grade)
    rows = []
    for t in range(0, 3500 if steer else 8000, ms):
        if steer:
            gas = 0.6 if t < 2500 else 0 if t < 3000 else -0.5
        else:
            gas = 1 if t < 1500 else 0 if t < 2000 else -1
        out = m.step(ms/1000, gas, steer if t >= 2000 else 0)
        fx = p.mass * out.long_accel
        nf, nr = m._axle_loads(out.long_accel)
        cf, cr = m._lateral_capacity(out.long_accel)
        fy = p.mass * out.lat_accel
        if out.speed > _KINEMATIC_MAX_SPEED:
            moment = p.Iz * out.yaw_accel
            front = (p.com_b * fy + moment) / (p.com_a + p.com_b)
        else:
            # В кинематике нет уравнения моментов. Для диагностики делим
            # суммарную силу пропорционально остаткам эллипсов трения.
            front = fy * cf / (cf + cr) if cf + cr else 0.0
        rear = fy - front
        uf = math.hypot(share * fx, front) / (p.tire_mu * nf)
        ur = math.hypot((1-share) * fx, rear) / (p.tire_mu * nr)
        assert max(uf, ur) <= 1 + 1e-8, (case, share, height, t, out, uf, ur)
        rows.append((fx, nf, nr, cf, cr, out.slip_ratio, out.yaw_rate,
                     out.speed, uf, ur, m._wheels_spinning))
    return np.array(rows)


def metrics(data, ms, reference):
    fx, nf, nr, _, _, slip, yaw, speed, uf, ur, spin = data.T
    start = np.flatnonzero(spin)
    stop = np.flatnonzero((speed < 0) & (np.arange(len(speed)) * ms >= 2000))
    # Сравнение в общих точках времени (конец каждых 10 мс).
    diffs = abs(data[10//ms-1::10//ms] - reference[9::10]).max(axis=0)
    return [nf.min(), nr.min(), abs(nf - nr).max()/2,
            (start[0]+1)*ms/1000 if start.size else "none", spin.sum()*ms/1000,
            abs(slip).max(), uf.max(), ur.max(), abs(yaw).max(),
            (stop[0]+1)*ms/1000 if stop.size else "none",
            diffs[7], diffs[6], diffs[5], diffs[0]]


def plot(drive, traces):
    fig, axes = plt.subplots(7, 4, figsize=(15, 11), sharex="col", sharey="row")
    titles = ["Прямая", "Подъём 10°", "Спуск 10°", "Левый поворот"]
    for col, case in enumerate(("flat", "up", "down", "left")):
        axes[0, col].set_title(titles[col])
        axes[-1, col].set_xlabel("Время, с")
        for h, color, style in [(0, "#a84520", "-"), (0.06, "#006e86", "--")]:
            data = traces[case, h]
            time = (np.arange(len(data))+1)*0.002
            for i, label in enumerate(LABELS):
                ax = axes[i, col]
                ax.plot(time, data[:, i], style, color=color, lw=1.5, label=f"h = {h} м")
                ax.grid(alpha=0.2)
                ax.set_xlim(0, time[-1])
                if col == 0:
                    ax.set_ylabel(label)
    fig.suptitle(f"{drive}   •   Перенос нагрузки при μ = 0,8   •   Шаг 2 мс", weight="bold")
    fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="upper center",
               ncol=2, frameon=False, bbox_to_anchor=(0.5, 0.96))
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    fig.savefig(ROOT / f"los-581-{drive}.png", dpi=125)
    plt.close(fig)


def main():
    with (ROOT / "los-581.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow("drive case h_m dt_ms min_Nf_N min_Nr_N peak_transfer_N "
                        "spin_start_s spin_total_s peak_abs_slip peak_use_f peak_use_r "
                        "peak_abs_yaw_rad_s reverse_start_s max_dv_ms max_dr_rad_s "
                        "max_dslip max_dFx_N".split())
        for drive, share in DRIVES.items():
            traces = {}
            for case in CASES:
                for h in (0, 0.06):
                    reference = run(share, h, case, 1)
                    for ms in (1, 2, 5):
                        data = reference if ms == 1 else run(share, h, case, ms)
                        if ms == 2:
                            traces[case, h] = data
                        values = metrics(data, ms, reference)
                        writer.writerow([drive, case, h, ms, *[
                            v if isinstance(v, str) else f"{v:.7g}" for v in values]])
            plot(drive, traces)


if __name__ == "__main__":
    main()
