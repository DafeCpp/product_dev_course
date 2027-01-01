"""Reproduce the LOS-593 comparisons from firmware/sim."""

import csv
import math
from dataclasses import replace
from pathlib import Path
from time import perf_counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from simlib import VehicleModel, get_profile
from simlib.driveline import Gears, catalog_vesc
from simlib.suspension import bump

HERE = Path(__file__).parent
P = get_profile("himoto_sct16_catalog")
G = Gears.from_params(P)
IDEAL = replace(P, rotor_inertia=0, shaft_inertia=0, carrier_inertia=0, shaft_damping=0)
CASES = {
    "straight": 4.5,
    "front": 1.2,
    "rear": 1.2,
    "one": 1.0,
    "axle": 1.0,
    "diagonal": 1.0,
    "arc": 2.0,
    "mirror": 2.0,
    "radii": 0.5,
    "vesc": 2.0,
    "stand": 2.0,
}


def run(name, mode, dt=0.002):
    p = P if mode == "catalog" else replace(IDEAL, shaft_4wd=int(mode == "shaft"))
    duration = CASES.get(name, 0.6)
    if name == "radii":
        p = replace(p, front_radius_scale=1.02)
    road = None
    if name == "bump":
        p = replace(
            p,
            suspension=1,
            lateral_load_transfer=0,
            Ixx_s=0.004,
            Iyy_s=0.008,
            unsprung_mass_front=0.04,
            unsprung_mass_rear=0.04,
            ks_front=950,
            ks_rear=950,
            cs_front=4,
            cs_rear=4,
            kt_front=5000,
            kt_rear=5000,
            bump_front=0.01,
            bump_rear=0.01,
            droop_front=0.01,
            droop_rear=0.01,
        )

        def road(x, y, t, k):
            return bump(x - 0.3, 0.007) if y > 0 else 0.0

    c = None
    if name in ("vesc", "stand"):
        c = replace(
            catalog_vesc(p), source="bench", charge_a=2, wheels_up=name == "stand"
        )
    m = VehicleModel(p, True, vesc=c, road=road)
    if name == "stand":
        m.bench_normals = (0.0,) * 4
    if name in ("arc", "mirror", "radii", "bump"):
        m.state.v = 2.0
        m.state.omega = (2.0 / p.wheel_radius_m,) * 4
    records = []
    elapsed = 0.0
    for i in range(round(duration / dt)):
        t = i * dt
        motor = 0.0
        steer = 0.0
        if name == "straight":
            motor = 0.02 * min(t / 0.5, 1) if t < 1.5 else 0.0
            if t >= 2.5:
                motor = -min(0.02, max(0.0, m.state.v * 0.2))
        elif name in ("front", "rear"):
            motor = 0.02
            mu = (0.1, 0.1, 0.8, 0.8) if 0.3 <= t < 0.8 else (0.8,) * 4
            m.local_mu = mu if name == "front" else mu[::-1]
        elif name in ("one", "axle", "diagonal"):
            motor = 0.012
            weights = {
                "one": (0, 2, 1, 1),
                "axle": (0, 0, 2, 2),
                "diagonal": (0, 2, 2, 0),
            }
            m.bench_normals = tuple(
                x * p.mass * p.gravity_ms2 / 4
                for x in (weights[name] if 0.3 <= t < 0.6 else (1,) * 4)
            )
        elif name in ("arc", "mirror"):
            steer = (0.6 if name == "arc" else -0.6) * min(1, t / 0.5, (2 - t) / 0.5)
        elif c:
            m.vesc.command(
                4 if t < 0.7 else (5 if t < 1.4 else -4), brake=0.7 <= t < 1.4
            )
        # Prescribe motor torque at the mechanical port, bypassing input lag.
        accel = motor * G.ratio / (p.mass * p.wheel_radius_m)
        m.state.accel = accel
        throttle = (
            math.copysign(0.05 + 0.95 * abs(accel) / p.max_accel, accel)
            if accel
            else 0.0
        )
        start = perf_counter()
        o = m.step(dt, throttle, steer)
        elapsed += perf_counter() - start
        for span, z in o.substeps or ((dt, o),):
            t += span
            b = z.driveline
            w = np.array([k.omega for k in z.contacts])
            f, r = w[:2].mean(), w[2:].mean()
            side = np.array([k.torque for k in z.contacts])
            branch = b.inputs if b else side.reshape(2, 2).sum(axis=1) / G.final
            rotor = (f + r) * G.ratio / 2
            point = m.vesc.last if c else None
            loss = sum(k.fx * k.slip_speed - k.fy * k.vy for k in z.contacts)
            records.append(
                {
                    "t": t,
                    "dt": span,
                    "w": w,
                    "carriers": (f, r),
                    "rotor": rotor,
                    "shaft": rotor / G.primary,
                    "erpm": rotor * 60 / math.pi,
                    "inputs": branch,
                    "side": side,
                    "fx": [k.fx for k in z.contacts],
                    "normal": [k.normal for k in z.contacts],
                    "slip": [k.kappa for k in z.contacts],
                    "speed": z.speed,
                    "ax": z.long_accel,
                    "loss": b.loss_w if b else 0.0,
                    "tire": loss,
                    "motor": (point.motor_nm if c else motor) * rotor,
                    "shaft_w": point.shaft_w if c else 0.0,
                    "copper": point.copper_w if c else 0.0,
                    "error_ms": z.wheel_speed - z.speed,
                    "battery": point.vbus * point.ibat if c else 0.0,
                    "iq": point.iq_actual if c else 0.0,
                    "circ": b.circulating_w if b else 0.0,
                    "yaw": z.yaw_rate,
                    "mz": z.yaw_accel * p.Iz,
                    "residual": z.residual,
                    "err": abs(f - r) * G.final,
                    "air": any(k.normal == 0 for k in z.contacts),
                }
            )
    d = {k: np.array([row[k] for row in records]) for k in records[0]}
    stop = (d["t"] > 2.5) & (d["speed"] > 0.001)
    stats = {
        "case": name,
        "model": mode,
        "ms": dt * 1000,
        "max_delta_shaft": max(d["err"]),
        "max_circ_W": max(d["circ"]),
        "slip_s": d["dt"][np.max(abs(d["slip"]), axis=1) > 0.05].sum(),
        "peak_accel": max(d["ax"]),
        "brake_m": d["dt"][stop] @ d["speed"][stop] if name == "straight" else None,
        "motor_J": d["dt"] @ d["motor"],
        "battery_J": d["dt"] @ d["battery"] if c else None,
        "max_speed_error": max(abs(d["error_ms"])),
        "iq_min": min(d["iq"]) if c else None,
        "iq_max": max(d["iq"]) if c else None,
        "copper_J": d["dt"] @ d["copper"] if c else None,
        "rotor_J": d["dt"] @ d["shaft_w"] if c else None,
        "gear_J": d["dt"] @ d["loss"],
        "tire_J": d["dt"] @ d["tire"],
        "max_erpm": max(d["erpm"]),
        "min_erpm": min(d["erpm"]),
        "peak_yaw": max(abs(d["yaw"])),
        "peak_Mz": max(abs(d["mz"])),
        "air_s": d["dt"] @ d["air"],
        "residual": max(d["residual"]),
        "us": elapsed * 1e6 * dt / duration,
    }
    return d, stats


def main():
    results = []
    traces = {}
    for name in CASES:
        for mode in ("divider", "shaft", "catalog"):
            d, row = run(name, mode)
            traces[name, mode] = d
            results.append(row)
            j = np.searchsorted(d["t"], 0.5)
            print(
                name,
                mode,
                round(d["speed"][-1], 4),
                round(d["ax"][j], 3),
                np.round(d["inputs"][j], 5),
                round(d["erpm"][j]),
                flush=True,
            )
    for name, dt in [("bump", 0.002), ("arc", 0.001), ("arc", 0.005)]:
        d, row = run(name, "catalog", dt)
        results.append(row)
        print(name, dt, row, flush=True)
    with (HERE / "los-593.csv").open("w", newline="") as file:
        w = csv.DictWriter(file, fieldnames=results[0], lineterminator="\n")
        w.writeheader()
        for row in results:
            w.writerow(
                {k: f"{v:.8g}" if isinstance(v, float) else v for k, v in row.items()}
            )
    plot(traces)


def plot(traces):
    fig, axes = plt.subplots(5, 3, figsize=(14, 11), sharex="col", layout="constrained")
    for col, name in enumerate(("front", "one", "arc")):
        d = traces[name, "shaft"]
        for ax, key, label in zip(
            axes[:, col],
            ("w", "inputs", "side", "slip", "fx"),
            (
                "Wheels [rad/s]",
                "Branch input [Nm]",
                "Half-shaft [Nm]",
                "Slip ratio",
                "Fx [N]",
            ),
            strict=True,
        ):
            ax.plot(d["t"], d[key])
            ax.set_ylabel(label)
            ax.grid(alpha=0.22)
        axes[0, col].set_title(name)
        axes[-1, col].set_xlabel("t [s]")
    axes[0, 0].legend(["FL", "FR", "RL", "RR"], ncol=2)
    axes[1, 0].legend(["Front", "Rear"])
    fig.savefig(HERE / "los-593-contact.png", dpi=115)
    fig, axes = plt.subplots(4, 3, figsize=(14, 9), sharex="col", layout="constrained")
    for col, name in enumerate(("front", "arc", "vesc")):
        for mode in ("divider", "shaft", "catalog"):
            d = traces[name, mode]
            t = d["t"]
            axes[0, col].plot(t, d["carriers"][:, 0], label=mode)
            axes[0, col].plot(
                t, d["carriers"][:, 1], "--", color=axes[0, col].lines[-1].get_color()
            )
            axes[1, col].plot(t, d["rotor"])
            axes[2, col].plot(t, d["motor"])
            axes[3, col].plot(t, d["loss"] + d["tire"])
        axes[0, col].set_title(name)
        for ax, label in zip(
            axes[:, col],
            ("Carriers [rad/s]", "Rotor [rad/s]", "Motor [W]", "Gear + tire loss [W]"),
            strict=True,
        ):
            ax.set_ylabel(label)
            ax.grid(alpha=0.22)
        axes[-1, col].set_xlabel("t [s]")
    axes[0, 0].legend()
    fig.savefig(HERE / "los-593-power.png", dpi=115)


if __name__ == "__main__":
    main()
