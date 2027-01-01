"""LOS-586. python -m reports.convergence"""

import csv
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from simlib.convergence import CASES, RATES, REFERENCE, errors, events, simulate


def plot(traces):
    fig, axes = plt.subplots(2, 1, figsize=(9, 5.8), sharex=True)
    for (hz, rows), color in zip(traces.items(), ("#bc5424", "#bc8d14", "#168277", "#456db2", "#2c2747")):
        t = np.arange(1, len(rows)+1)/hz
        for ax, col in zip(axes, (2, 3)):
            ax.step(t, rows[:, col], where="post", label=f"{hz} Гц", color=color, lw=1.6)
    for ax in axes:
        ax.grid(alpha=0.2)
        ax.set_xlim(2.45, 2.515)
    axes[0].set_ylim(0.1, 0.75)
    axes[1].set_ylim(-3.35, 0.3)
    for v in (0.2, 0.3, 0.5):
        axes[0].axhline(v, ls=":", color="#555555", lw=1)
    axes[0].set_ylabel("Скорость, м/с")
    axes[1].set_ylabel("Рыскание, рад/с")
    axes[1].set_xlabel("Время, с")
    fig.suptitle("Выход из заноса в змейке при μ = 0,7")
    fig.legend(*axes[0].get_legend_handles_labels(), loc="upper center", ncol=5,
               bbox_to_anchor=(0.5, 0.94))
    fig.tight_layout(rect=(0, 0, 1, 0.89))
    fig.savefig(Path(__file__).with_name("los-586-transition.png"), dpi=135)
    plt.close(fig)


def main():
    report = []
    times = []
    traces = {}
    for case, mu in CASES:
        ref = simulate(case, mu, REFERENCE)
        for hz in (*RATES, REFERENCE):
            rows = ref if hz == REFERENCE else simulate(case, mu, hz)
            if case == 'snake' and mu == 0.7:
                traces[hz] = rows
            info = dict(case=case, mu=mu, hz=hz)
            for name, value in events(rows, hz).items():
                times.append(dict(**info, event=name, seconds=value))
            dp, dv, dr, day, mean_r, mean_ay = errors(rows, ref)
            report.append(dict(**info, position_m=dp, speed_m_s=dv, yaw_rad_s=dr,
                               ay_m_s2=day, mae_yaw_rad_s=mean_r, mae_ay_m_s2=mean_ay,
                               peak_beta_deg=np.degrees(abs(rows[:, 5]).max()),
                               peak_slip=abs(rows[:, 6]).max()))
    plot(traces)
    for suffix, data in (("", report), ("-events", times)):
        path = Path(__file__).with_name(f"los-586{suffix}.csv")
        with path.open("w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=data[0], lineterminator="\n")
            writer.writeheader()
            for row in data:
                writer.writerow({k: f"{v:.9g}" if isinstance(v, float) else v for k, v in row.items()})


if __name__ == "__main__":
    main()
