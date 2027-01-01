"""LOS-587. python -m reports.ride_validation /path/to/los32"""

import argparse
import csv
import hashlib
from pathlib import Path
from statistics import median
from time import perf_counter

import matplotlib.pyplot as plt
import numpy as np

from simlib.ride_validation import CHANNELS, metrics, read_los213, replay

ROOT = Path(__file__).parent
RIDES = {
    "forward_back": "b23f643729ae7f018e8bb508dd7dab6c7399ea27dbc25fa75671571c7dee91be",
    "snake": "45046961610d53375d95380822095571273f642444d854bb0c43150175c7bfc9",
    "left_round": "8ff494e466070c78ce893cf6db20173a1db96b3cc2d3fd8a2b2450e6c35342a4",
    "right_round": "2aa575ed6574cebd279982870c1db5a252212fdd7eaecccbe38c4125fd673816",
}


def plot(name, ride, coarse, fine):
    fig, axes = plt.subplots(6, 2, figsize=(13, 9), sharex=True,
                             gridspec_kw={"width_ratios": [2, 1]})
    time = ride.time_ms/1000
    axes[0, 0].set_title(f"{name}   ·   Запись и модель")
    axes[0, 1].set_title("Разность моделей   ·   2000 − 500 Гц")
    for i, label in enumerate(("Газ", "Руль")):
        axes[i, 0].step(time, ride.applied[:, i], where="post", lw=1, color="#404e5d")
        axes[i, 0].set_ylabel(label)
        axes[i, 1].axis("off")
    for i, label in enumerate(("r, °/с", "ax, м/с²", "ay, м/с²", "|v|, м/с")):
        left, right = axes[i+2]
        left.set_ylabel(label)
        left.plot(time, ride.measured[:, i], color="#838993", lw=0.8, alpha=0.8)
        left.plot(time, coarse[:, i], color="#c15b15", lw=2)
        left.plot(time, fine[:, i], color="#005e76", lw=1, ls="--")
        right.plot(time, fine[:, i]-coarse[:, i], color="#005e76", lw=0.9)
        right.set_ylabel(label)
    for ax in axes.flat:
        ax.grid(alpha=0.2)
        ax.set_xlim(0, time[-1])
    for ax in axes[-1]:
        ax.set_xlabel("Время, с")
    axes[0, 1].legend(axes[2, 0].lines, ("Телеметрия (скорость EKF)", "500/500 Гц",
                                         "2000/500 Гц"), loc="center")
    fig.tight_layout()
    fig.savefig(ROOT / f"los-587-{name}.png", dpi=120)
    plt.close(fig)


def main(folder):
    rows = []
    for name, digest in RIDES.items():
        path = folder / f"telemetry_log_{name}.csv"
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"{path}: требуется исходный файл LOS-32")
        ride = read_los213(path)
        pred = {}
        for rate in (500, 2000):
            durations = []
            for _ in range(3):
                start = perf_counter()
                pred[rate] = replay(ride, rate)
                durations.append(perf_counter()-start)
            print(name, rate, f"{median(durations):.4f} s")
            delayed = replay(ride, rate, delay_ms=10)
            windows = {"full": slice(None)}
            if name == "forward_back":
                # Состояние до окна сохраняется. Меняется только маска метрики.
                t = ride.time_ms
                windows["launch"] = (4000 <= t) & (t < 6000)
                windows["slowdown"] = (6000 <= t) & (t < 6750)
            for window, mask in windows.items():
                measured = ride.measured[mask]
                base = metrics(pred[rate][mask], measured)
                shifted = metrics(delayed[mask], measured)
                gap = metrics(pred[rate][mask], pred[500][mask])
                for i, channel in enumerate(CHANNELS):
                    rows.append(dict(ride=name, window=window, samples=len(measured),
                                     physics_hz=rate, channel=channel,
                                     rmse=base[i][0], peak_abs=base[i][1],
                                     rmse_delay10=shifted[i][0],
                                     rms_vs_500=gap[i][0], peak_vs_500=gap[i][1],
                                     initial_std=np.std(ride.measured[:30, i])))
        plot(name, ride, pred[500], pred[2000])
    with (ROOT / "los-587.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: f"{v:.9g}" if isinstance(v, float) else v for k, v in row.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    main(parser.parse_args().folder)
