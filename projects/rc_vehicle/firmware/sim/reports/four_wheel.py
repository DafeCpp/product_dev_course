"""Reproduce LOS-590 experiments: python -m reports.four_wheel."""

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
from simlib.four_wheel import NAMES
from simlib.vesc_config import HIMOTO_SIL

HERE = Path(__file__).parent
PROFILE = get_profile("four_wheel")
CASES = [
    "straight",
    "bicycle",
    "turn",
    "parallel",
    "split",
    "split-R",
    "brake",
    "brake-R",
    "FL",
    "FR",
    "vesc_pwm",
]


def run(case, dt, share=0.5, height=0.0):
    old = case == "bicycle"
    pwm = case == "vesc_pwm"
    p = replace(
        PROFILE,
        four_wheel=int(not old),
        wheel_inertia_eq_kg_m2=0.00048 if old else 0.0,
        drive_front_share=share,
        com_height_m=height,
        ackermann=int(case != "parallel"),
    )
    m = VehicleModel(p, True, vesc=HIMOTO_SIL if pwm else None)
    s = m.state
    braking = case.startswith("brake")
    turning = case in ("turn", "parallel", "arc", "vesc_pwm")
    if case.startswith(("split", "brake")):
        m.local_mu = (
            (0.8, 0.2, 0.8, 0.2) if case.endswith("-R") else (0.2, 0.8, 0.2, 0.8)
        )
    s.v = s.wheel_v = 3.0 if braking else 2.0 if turning else 0.0
    s.omega = (s.v / 0.04,) * 4
    duration = (
        2.5
        if case in ("straight", "bicycle")
        else 2
        if turning
        else 1.5
        if case in NAMES or braking
        else 1
    )
    rows = []
    hits = []
    elapsed = 0.0
    for i in range(round(duration / dt)):
        t = i * dt
        steering = 0.0
        accel = 3.3
        if turning:
            steering = 0.4 * min(t / 0.5, 1.0, (2 - t) / 0.5)
            accel = 3.3 if case in ("arc", "vesc_pwm") and 0.5 <= t < 1.3 else 0.0
        elif braking:
            accel = -3.3
        elif case in ("straight", "bicycle") and t >= 1:
            accel = 0.0 if t < 1.5 else -3.3
        elif case in NAMES:
            m.local_mu = tuple(
                0.05 if n == case and 0.3 <= t < 0.6 else 0.8 for n in NAMES
            )
        # Exact equilibrium of the lag for prescribed Tw = m R accel.
        if not pwm:
            s.accel = accel
        throttle = (
            (1.0 if accel else 0.0)
            if pwm
            else math.copysign(0.05 + 0.95 * abs(accel) / 8, accel)
        )
        start = perf_counter()
        o = m.step(dt, throttle, steering)
        elapsed += perf_counter() - start
        energy = (
            3 * (s.v * s.v + s.vy * s.vy)
            + 0.05 * s.r**2
            + 0.00012 * sum(w * w for w in s.omega)
        ) / 2
        if old:
            energy = 1.5 * s.v**2 + 0.00024 * (s.wheel_v / 0.04) ** 2
        row = {
            "t": t + dt,
            "x": s.x,
            "y": s.y,
            "v": s.v,
            "a": o.long_accel,
            "r": s.r,
            "mz": o.yaw_accel * p.Iz,
            "residual": 0. if old else o.residual,
            "energy": energy,
            "erpm": s.wheel_v / 0.04 * HIMOTO_SIL.gear_ratio * 60 / math.pi,
        }
        if pwm:
            point = m.vesc.last
            row.update(ibat=point.ibat, iq=point.iq_actual)
            assert point.ibat <= HIMOTO_SIL.discharge_a + 1e-8
        for c in (() if old else o.contacts):
            h = c.patch
            limit = c.normal * c.mu
            signals = {
                "x": s.x + math.cos(s.psi) * h.x - math.sin(s.psi) * h.y,
                "y": s.y + math.sin(s.psi) * h.x + math.cos(s.psi) * h.y,
                "omega": c.omega,
                "roll": c.vx / 0.04,
                "k": c.kappa,
                "alpha": c.alpha,
                "n": c.normal,
                "fx": c.fx,
                "fy": c.fy,
                "use": math.hypot(c.fx, c.fy) / limit if limit else 0.0,
                "slide": int(c.mode == "slide"),
            }
            row.update({h.name + k: v for k, v in signals.items()})
            if h.name == case and t >= 0.6 and not signals["slide"]:
                hits.append(t + dt - 0.6)
        rows.append(row)
        if braking and s.v <= 0:
            break
    data = {key: np.array([r[key] for r in rows]) for key in rows[0]}
    stats = {
        "case": case,
        "dt_ms": dt * 1000,
        "front": share,
        "h": height,
        "steps": len(rows),
        "x": s.x,
        "y": s.y,
        "v": s.v,
        "peak_v": max(data["v"]),
        "peak_energy": max(data["energy"]),
        "peak_mz": data["mz"][abs(data["mz"]).argmax()],
        "peak_r": data["r"][abs(data["r"]).argmax()],
        "peak_erpm": max(abs(data["erpm"])),
        "recovery_s": min(hits, default=""),
        "residual": max(data["residual"]),
        "peak_ibat": max(data.get("ibat", [0.0])),
        "peak_iq": max(data.get("iq", [0.0])),
    }
    for n in NAMES:
        stats[n + "_peak_slip"] = max(abs(data[n + "k"])) if not old else ""
        stats[n + "_slide_s"] = sum(data[n + "slide"]) * dt if not old else ""
    return data, stats, elapsed


def plot(data):
    fig, axes = plt.subplots(4, 3, figsize=(14, 11), layout="constrained")
    path, *others = axes.flat
    for case, style in [("turn", "-"), ("parallel", "--")]:
        d = data[case]
        path.plot(d["x"], d["y"], "k" + style, label=case)
        for i, n in enumerate(NAMES):
            path.plot(d[n + "x"], d[n + "y"], style, color=f"C{i}", lw=0.8)
    path.set_aspect("equal", adjustable="datalim")
    path.set_title("CoM + patches, m")
    path.legend(fontsize=7)
    for ax, (case, key, unit) in zip(
        others,
        [
            ("turn", "omega", "rad/s"),
            ("turn", "alpha", "rad"),
            ("FL", "k", "ratio"),
            ("FL", "fx", "N"),
            ("FL", "use", "ratio"),
            ("arc", "n", "N"),
            ("arc", "fy", "N"),
            ("split", "mz", "N m"),
            ("split", "r", "rad/s"),
            ("FL", "erpm", "eRPM"),
            ("vesc_pwm", "ibat", "A"),
        ],
    ):
        d = data[case]
        if key in d:
            for label in {
                "split": ["split", "split-R", "brake", "brake-R"],
                "FL": ["FL", "straight"],
            }.get(case, [case]):
                ax.plot(data[label]["t"], data[label][key], label=label)
        else:
            for i, n in enumerate(NAMES):
                ax.plot(d["t"], d[n + key], label=n)
                if key == "omega":
                    ax.plot(d["t"], d[n + "roll"], "--", color=f"C{i}")
        ax.set_title(f"{case} · {key} [{unit}] vs t [s]")
        ax.legend(fontsize=7, ncol=2)
        ax.grid(alpha=0.25)
    fig.savefig(HERE / "los-590.png", dpi=115)


def main():
    data = {}
    run("split", 0.005)  # warm up SciPy before timing
    cases = [(case, 0.5, 0.0) for case in CASES] + [
        ("arc", s, h) for s in (0.0, 0.5, 1.0) for h in (0.0, 0.06)
    ]
    with (HERE / "los-590.csv").open("w", newline="") as file:
        for dt in (0.002, 0.001, 0.005):
            for case, share, h in cases:
                d, stats, elapsed = run(case, dt, share, h)
                if not data:
                    writer = csv.DictWriter(file, fieldnames=stats, lineterminator="\n")
                    writer.writeheader()
                writer.writerow(
                    {
                        k: f"{v:.9g}" if isinstance(v, float) else v
                        for k, v in stats.items()
                    }
                )
                if dt == 0.002 and share == 0.5:
                    data[case] = d
                if case in ("straight", "bicycle"):
                    print(case, dt, len(d["t"]), round(elapsed, 4))
    plot(data)


if __name__ == "__main__":
    main()
