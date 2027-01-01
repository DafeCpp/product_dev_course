"""LOS-584. Из firmware/sim: python -m reports.himoto_vesc [каталог трасс]."""

import csv
import itertools
import sys
from dataclasses import replace
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from simlib import SimParams, VehicleModel
from simlib.vesc_config import HIMOTO_SIL

ROOT = Path(__file__).parent
DT = 0.002
MODES = ["safe_start", "coast", "forward", "brake", "wait_neutral",
         "reverse", "current", "timeout", "fault"]


def cases():
    for limit in (5000, 10000, 20000):
        yield f"usb_{limit}", replace(HIMOTO_SIL, source="bench", wheels_up=True,
                                     max_erpm=limit, drive_scale=0.5, brake_scale=0,
                                     power_w=20), 0.9, 2 + DT
    for charge, duration in ((0, 18), (2, 5)):
        for mode in ("reverse", "hold"):
            yield f"{mode}_{charge}", replace(HIMOTO_SIL, charge_a=charge), 0.9, duration+1.5
    for mu, voc, rb in itertools.product((0.4, 0.9), (10.6, 11.5), (0.02, 0.12)):
        yield f"load_{mu}_{voc}_{rb}", replace(HIMOTO_SIL, voc_v=voc, battery_ohm=rb), mu, 5
    for loss in ("neutral", "ppm_loss", "usb_loss"):
        source = "bench" if loss == "usb_loss" else "vesc_pwm"
        yield loss, replace(HIMOTO_SIL, source=source), 0.9, 4


def run(name, config, mu, duration):
    p = SimParams(mass=2, wheel_radius_m=0.04, wheel_inertia_eq_kg_m2=0.00048, tire_mu=mu)
    m = VehicleModel(p, dynamic=True, vesc=config)
    d = m.vesc
    rows = []
    for i in range(round(duration / DT)):
        t = i * DT
        gas = 0.0
        if name.startswith("usb_"):
            if name == "usb_loss":
                if t < 2:
                    d.command(0 if t < 0.2 else 6)
            else:
                d.command(2.5*t)
        elif name.startswith(("reverse", "hold")):
            if t >= 0.2:
                gas = 0.6 if t < 2.2 else -0.5
            if name.startswith("reverse") and duration-1.5 <= t < duration-1:
                gas = 0
        elif name.startswith("load"):
            gas = float(t >= 0.2)
        elif t >= 0.2:
            gas = 0.6 if t < 2 else 0
            d.ppm_connected = name != "ppm_loss" or t < 2

        u0, v0 = m.state.wheel_v, m.state.v
        out = m.step(DT, gas, 0)
        a = d.last
        # Мощность на колёсах в начале интервала, электрика без накопления.
        loss = a.copper_w + a.gear_loss_w + a.battery_loss_w
        row = dict(time_s=t, input=gas if config.source == "vesc_pwm" else d.request.amps,
                   pulse_us=d.pulse, mode=d.request.mode, requested_a=a.iq_requested,
                   iq_a=a.iq_actual, ibat_a=a.ibat, vbus_v=a.vbus, duty=a.duty,
                   erpm=a.erpm, rpm=a.rpm, motor_nm=a.motor_nm, wheel_nm=a.wheel_nm,
                   limits=" ".join(a.limits), timeout=d.request.mode == "timeout",
                   fault=d.request.mode == "fault", battery_w=config.voc_v*a.ibat,
                   dc_w=a.vbus*a.ibat, shaft_w=a.shaft_w, loss_w=loss,
                   residual_w=a.balance_w, wheel_ms=u0, body_ms=v0,
                   slip=out.slip_ratio, x_m=m.state.x, fx_n=p.mass*out.long_accel)
        rows.append(row)
    return rows


def summary(name, rows):
    def col(key):
        return np.array([r[key] for r in rows])

    def first(mask):
        indices = np.flatnonzero(mask)
        return indices[0]*DT if indices.size else None

    v = col("body_ms")
    t = col("time_s")
    erpm = abs(col("erpm"))
    start = first(abs(col("requested_a")) > 0)
    target = first(erpm >= 0.9*erpm.max())
    braking = name.startswith(("reverse", "hold"))
    stop = first((t >= 2.2) & (v <= 0.01)) if braking else None
    distance = None
    if stop is not None:
        distance = rows[round(stop/DT)-1]["x_m"] - rows[round(2.2/DT)-1]["x_m"]
    loss = name in ("neutral", "ppm_loss", "usb_loss")
    off = first((t >= 2) & (col("iq_a") == 0)) if loss else None
    return dict(case=name, peak_erpm=erpm.max(), peak_iq_a=abs(col("iq_a")).max(),
                peak_ibat_a=col("ibat_a").max(), min_ibat_a=col("ibat_a").min(),
                min_vbus_v=col("vbus_v").min(), peak_slip=abs(col("slip")).max(),
                peak_body_ms=abs(v).max(), t90_s=target-start,
                limited_s=DT*sum(bool(r["limits"]) for r in rows),
                battery_limit_s=DT*sum("discharge" in r["limits"] or "undervoltage"
                                       in r["limits"] for r in rows),
                braking_s=stop-2.2 if stop else None, braking_m=distance,
                off_delay_s=off-2 if off else None, end_ms=v[-1],
                energy_j=DT*sum(col("battery_w")), loss_j=DT*sum(col("loss_w")),
                max_residual_w=abs(col("residual_w")).max())


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: f"{v:.9g}" if isinstance(v, float) else v for k, v in row.items()})


def plot(name, traces):
    panels = [("input", "Команда"), ("mode", "Режим"), ("requested_a iq_a", "iq, А"),
              ("ibat_a", "Ibat, А"), ("vbus_v", "Vbus, В"), ("duty", "Duty"),
              ("erpm", "eRPM"), ("motor_nm wheel_nm", "Момент, Н·м"),
              ("wheel_ms body_ms", "Скорость, м/с"), ("shaft_w dc_w", "Мощность, Вт")]
    fig, axes = plt.subplots(len(panels), len(traces), figsize=(5*len(traces), 16), sharex="col")
    for j, (title, rows) in enumerate(traces):
        t = [r["time_s"] for r in rows]
        axes[0, j].set_title(title)
        axes[-1, j].set_xlabel("Время, с")
        for i, (keys, label) in enumerate(panels):
            ax = axes[i, j]
            for k, key in enumerate(keys.split()):
                values = [r[key] for r in rows]
                if key == "mode":
                    present = set(values)
                    levels = [mode for mode in MODES if mode in present]
                    values = [levels.index(mode) for mode in values]
                    ax.set_yticks(range(len(levels)), levels, fontsize=8)
                ax.plot(t, values, drawstyle="steps-post" if key == "mode" else "default",
                        linestyle=["-", "--"][k], lw=1.6, color=["#006786", "#ce532a"][k])
            ax.set_xlim(0, t[-1])
            ax.grid(alpha=0.2)
            if j == 0:
                ax.set_ylabel(label)
    fig.suptitle("Himoto  •  SIL  •  2 мс", weight="bold")
    fig.text(0.5, 0.96, "Сплошная — запрос, вал, колёса, Pshaft     /     Пунктир — факт, выход передачи, кузов, Pdc",
             ha="center")
    fig.tight_layout(rect=(0, 0, 1, 0.945))
    fig.savefig(ROOT / f"los-584-{name}.png", dpi=120)
    plt.close(fig)


def main():
    traces = {}
    stats = []
    for name, config, mu, duration in cases():
        rows = run(name, config, mu, duration)
        traces[name] = rows
        stats.append(summary(name, rows))
        if len(sys.argv) > 1:
            folder = Path(sys.argv[1])
            folder.mkdir(parents=True, exist_ok=True)
            write_csv(folder / f"{name}.csv", rows)
    write_csv(ROOT / "los-584.csv", stats)
    plot("bench", [(f"USB • {rpm} eRPM", traces[f"usb_{rpm}"]) for rpm in (5000, 10000, 20000)])
    plot("ppm", [("Без заряда", traces["reverse_0"]), ("Заряд до 2 А", traces["reverse_2"]),
                 ("Без нейтрали • заряд до 2 А", traces["hold_2"])])
    plot("load", [(f"μ = {mu} • {v} В • {r} Ом", traces[f"load_{mu}_{v}_{r}"])
                  for mu, v, r in ((0.4, 11.5, 0.02), (0.9, 11.5, 0.02), (0.9, 10.6, 0.12))])
    plot("loss", [("Нейтраль", traces["neutral"]), ("Обрыв PPM", traces["ppm_loss"]),
                  ("Нет команд USB", traces["usb_loss"])])


if __name__ == "__main__":
    main()
