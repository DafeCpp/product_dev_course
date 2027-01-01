"""Reproduce the LOS-592 experiments with python -m reports.suspension."""

import csv
import math
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import find_peaks

from simlib import VehicleModel, get_profile, make_frame
from simlib.suspension import Motion, Suspension, bump
from simlib.vehicle_model import FourWheelOutput
from simlib.vesc_config import HIMOTO_SIL

HERE = Path(__file__).parent
P = replace(get_profile("suspension"), imu_offset_x_m=0.1, imu_offset_z_m=0.02)
FLAT = (0.0,) * 4


def bench(p, name, dt):
    s = Suspension(p, p.gravity_ms2)
    m = Motion()
    for i in range(round(3 / dt)):
        t = i * dt
        fx, fy = (
            (12 * (int(t < 1) - int(t >= 2)), 0)
            if name == "pitch"
            else (0, 18 * (int(t < 1) - int(1 <= t < 2)))
        )
        count = math.ceil(dt / s.max_dt)
        leaves = []
        for _ in range(count):
            z = s.prepare(m, dt / count, FLAT, FLAT, p.gravity_ms2).solve(fx, fy, True)
            m = z.motion
            o = FourWheelOutput(
                fx / p.mass, fy / p.mass, 0, 0, 0, vertical=z, residual=z.residual
            )
            leaves.append((dt / count, o))
        yield replace(
            o, substeps=tuple(leaves), residual=max(l.residual for _, l in leaves)
        )


def drive(p, name, dt):
    def road(x, y, t, k):
        if name == "FL":
            return bump(2 * t - 0.2) if k == 0 else 0
        if name == "both" or (name == "left" and y > 0) or (name == "right" and y < 0):
            return bump(x - 0.35)
        return 0.0

    m = VehicleModel(p, True, road=road, vesc=HIMOTO_SIL if name == "vesc" else None)
    if name != "vesc":
        m.state.v = 3 if name.startswith("sine") or name == "brake" else 2
        m.state.omega = (m.state.v / p.wheel_radius_m,) * 4
    duration = 1
    if name.startswith("sine"):
        hz = float(name[4:])
        duration = 2 / hz + 1
    if name == "vesc":
        duration = 2
    for i in range(round(duration / dt)):
        t = i * dt
        throttle = steer = 0
        if name == "vesc":
            throttle = 0.5 if 0.2 <= t < 1 else (-0.45 if 1 <= t < 1.6 else 0)
        elif name == "brake":
            steer = 0.4 * min(t / 0.3, 1)
            throttle = -0.5 if 0.4 <= t < 0.8 else 0
        elif name.startswith("sine") and t < duration - 1:
            steer = 0.4 * math.sin(math.tau * hz * t)
        yield m.step(dt, throttle, steer)


def run(p, name, dt=0.002):
    rows = []
    source = bench if name in ("pitch", "roll") else drive
    clock = perf_counter()
    for i, o in enumerate(source(p, name, dt)):
        f = make_frame(o, 0, p, with_mag=False)
        z = o.vertical
        leaves = o.substeps or ((dt, o),)
        ns = [
            l.vertical.normals if l.vertical else l.transfer.normals for _, l in leaves
        ]
        rows.append(
            {
                "t": (i + 1) * dt,
                "fx": o.long_accel * p.mass,
                "fy": o.lat_accel * p.mass,
                "q": z.motion.q[:3] if z else (0,) * 3,
                "v": z.motion.v[:3] if z else (0,) * 3,
                "d": z.travel if z else FLAT,
                "n": ns[-1],
                "s": z.springs if z else FLAT,
                "road": z.road if z else FLAT,
                "az": f.az - 1,
                "acc": (f.ax, f.ay, f.az - 1),
                "gyro": (f.gx, f.gy, f.gz),
                "error": o.residual,
                "nmin": np.min(ns),
                "nmax": np.max(ns),
                "rl": min(n[2] for n in ns),
                "air": sum(
                    t for (t, _), n in zip(leaves, ns, strict=True) if min(n) == 0
                ),
            }
        )
    us = (perf_counter() - clock) * 1e6 / len(rows)
    d = {k: np.array([r[k] for r in rows]) for k in rows[0]}
    stats = {
        "case": name,
        "model": "dynamic" if p.suspension else "static",
        "dt_ms": dt * 1000,
        "ks": p.ks_front,
        "cs": p.cs_front,
        "fx_min": min(d["fx"]),
        "fx_max": max(d["fx"]),
        "fy_abs": max(abs(d["fy"])),
        "roll_deg": max(abs(np.degrees(d["q"][:, 1]))),
        "pitch_deg": max(abs(np.degrees(d["q"][:, 2]))),
        "n_min": min(d["nmin"]),
        "n_max": max(d["nmax"]),
        "rl_min": min(d["rl"]),
        "air_ms": sum(d["air"]) * 1000,
        "rms_z_g": np.sqrt(np.mean(d["az"] ** 2)),
        "peak_z_g": max(abs(d["az"])),
        "residual": max(d["error"]),
        "us": round(us, 1),
    }
    if name in ("pitch", "roll"):
        k = 1 if name == "roll" else 2
        a = d["q"][: round(1 / dt), k]
        peaks = find_peaks(abs(a))[0]
        goal = abs(a[-1])
        stats.update(
            peak_ms=d["t"][peaks[0]] * 1000,
            freq=1 / ((peaks[1] - peaks[0]) * dt),
            overshoot_pct=100 * (max(abs(a)) / goal - 1),
            settle_ms=1000 * d["t"][np.where(abs(a - a[-1]) > 0.02 * goal)[0][-1] + 1],
        )
    if name.startswith("sine") and p.suspension:
        hz = float(name[4:])
        t = d["t"]
        mask = (t > 1 / hz) & (t <= 2 / hz)
        wave = np.exp(-1j * math.tau * hz * t[mask])
        angle = d["q"][:, 1]
        stats["lag_deg"] = np.angle(
            (wave @ d["fy"][mask]) / (wave @ angle[mask]), deg=True
        )
        stats["return_ms"] = (
            max(0, t[np.where(abs(angle) > 0.02 * max(abs(angle)))[0][-1]] - 2 / hz)
            * 1000
        )
    return d, stats


def main():
    stats = []
    traces = {}

    def add(p, case, dt=0.002):
        d, row = run(p, case, dt)
        stats.append(row)
        print(case, row["model"], dt, round(row["n_min"], 4), flush=True)
        return d

    for case in (
        "roll",
        "pitch",
        "both",
        "left",
        "right",
        "FL",
        "sine0.5",
        "sine1",
        "sine2",
        "vesc",
        "brake",
    ):
        traces[case] = add(P, case)
        if case.startswith("sine") or case in ("vesc", "brake"):
            traces[case + " static"] = add(
                replace(P, suspension=0, lateral_load_transfer=1), case
            )
    for param in ("ks", "cs"):
        for scale in (0.5, 2):
            val = getattr(P, param + "_front") * scale
            p = replace(P, **{param + "_" + end: val for end in ("front", "rear")})
            for case in ("roll", "left"):
                add(p, case)
    for dt in (0.00025, 0.001, 0.005):
        traces[dt] = add(P, "left", dt)
    ref = traces[0.00025]
    for dt in (0.001, 0.002, 0.005):
        d = traces["left" if dt == 0.002 else dt]
        print(
            dt,
            "max |z,roll,pitch| differences",
            np.max(
                abs(d["q"] - ref["q"][round(dt / 0.00025) - 1 :: round(dt / 0.00025)]),
                axis=0,
            ),
        )
    with (HERE / "los-592.csv").open("w", newline="") as file:
        w = csv.DictWriter(
            file,
            fieldnames=list(dict.fromkeys(k for row in stats for k in row)),
            lineterminator="\n",
        )
        w.writeheader()
        for row in stats:
            w.writerow(
                {k: f"{v:.7g}" if isinstance(v, float) else v for k, v in row.items()}
            )
    plot(traces)


def plot(traces):
    fig, axes = plt.subplots(4, 2, figsize=(12, 10), layout="constrained", sharex=True)
    d = traces["left"]
    for ax, key, label in zip(
        axes.flat,
        ("road", "d", "n", "s", "q", "v", "acc", "gyro"),
        (
            "Road [mm]",
            "Travel [mm]",
            "Normal [N]",
            "Suspension [N]",
            "Body [mm, mrad]",
            "Rate [mm/s, mrad/s]",
            "Acceleration minus rest [g]",
            "Gyro [deg/s]",
        ),
        strict=True,
    ):
        ax.plot(d["t"], d[key] * (1000 if key in ("road", "d", "q", "v") else 1))
        ax.set_title(label)
        ax.set_xlim(0, 0.65)
        ax.grid(alpha=0.25)
    for ax in axes[-1]:
        ax.set_xlabel("t [s]")
    axes[0, 0].legend(["FL", "FR", "RL", "RR"], ncol=4)
    axes[2, 0].legend(["z", "roll", "pitch"])
    axes[3, 0].legend(["x", "y", "z"])
    fig.savefig(HERE / "los-592-road.png", dpi=120)
    fig, axes = plt.subplots(3, 3, figsize=(13, 7), layout="constrained", sharex="col")
    for col, (name, k) in enumerate((("vesc", 2), ("sine2", 1), ("brake", 1))):
        for label in ("", " static"):
            d = traces[name + label]
            t = d["t"]
            axes[0, col].plot(t, d["fy" if k == 1 else "fx"], label=label or "dynamic")
            if not label:
                axes[1, col].plot(t, np.degrees(d["q"][:, k]))
            axes[2, col].plot(t, d["n"][:, 2])
        axes[0, col].set_title(name)
        axes[0, col].set_ylabel("Fy [N]" if k == 1 else "Fx [N]")
        axes[1, col].set_ylabel("Roll [deg]" if k == 1 else "Pitch [deg]")
        axes[2, col].set_ylabel("RL [N]")
        axes[2, col].set_xlabel("t [s]")
    axes[0, 0].legend()
    fig.savefig(HERE / "los-592-drive.png", dpi=120)


if __name__ == "__main__":
    main()
