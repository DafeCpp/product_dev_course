"""Reproduce the LOS-591 sweep with python -m reports.lateral_transfer."""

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

HERE = Path(__file__).parent
PROFILE = get_profile("four_wheel")
CASES = (
    "straight",
    "left",
    "right",
    "sine",
    "brake",
    "drive",
    "bank+",
    "bank-",
    "hold",
)


def run(case, dt, enabled, share, height=0.06, mu=0.8):
    p = replace(
        PROFILE,
        lateral_load_transfer=int(enabled),
        lateral_moment_front_share=share,
        com_height_m=height,
        tire_mu=mu,
    )
    bank = {"bank+": 10, "bank-": -10, "hold": 10}.get(case, 0)
    model = VehicleModel(p, True, bank_deg=bank)
    if case not in ("straight", "hold"):
        model.state.v = 3.0
        model.state.omega = (75.0,) * 4
    rows = []
    elapsed = 0.0
    for i in range(round(2 / dt)):
        t = i * dt
        steering = 0.4 * min(t / 0.5, 1.0, (2 - t) / 0.5)
        accel = 0.0
        if case in ("straight", "hold"):
            steering = 0.0
            if case == "straight":
                accel = 3.3 if t < 1 else -3.3
        elif case == "right":
            steering = -steering
        elif case == "sine":
            steering = 0.4 * math.sin(2 * math.pi * t)
        elif case in ("brake", "drive") and 0.5 <= t < 0.9:
            accel = 3.3 if case == "drive" else -3.3
        model.state.accel = accel
        throttle = math.copysign(0.05 + 0.95 * abs(accel) / 8, accel)
        start = perf_counter()
        out = model.step(dt, throttle, steering)
        elapsed += perf_counter() - start
        for duration, leaf in out.substeps or ((dt, out),):
            t += duration
            z = leaf.transfer
            front, rear, _ = z.ltr
            row = {
                "t": t,
                "dt": duration,
                "fy": z.fy,
                "r": leaf.yaw_rate,
                "req": z.requested,
                "real": z.front + z.rear,
                "res": z.residual,
                "cap": z.capacity,
                "front": front,
                "rear": rear,
                "lift": any(z.unloaded),
                "boundary": z.at_limit,
                "outside": z.outside,
                "error": leaf.residual,
                "eval": leaf.evaluations,
            }
            for c in leaf.contacts:
                limit = c.normal * c.mu
                n = c.patch.name
                row[n] = c.normal
                row[n + "use"] = math.hypot(c.fx, c.fy) / limit if limit else np.nan
                row[n + "k"] = c.kappa
                row[n + "reserve"] = c.lateral_capacity
                row[n + "drive"] = math.sqrt(max(0, limit**2 - c.fy**2))
            rows.append(row)
    d = {k: np.array([r[k] for r in rows]) for k in rows[0]}
    stats = {
        "case": case,
        "ms": dt * 1000,
        "mean_us": round(elapsed * 1e6 * dt / 2, 1),
        "on": int(enabled),
        "share": share,
        "h": height,
        "mu": mu,
        **{n + "_min": min(d[n]) for n in NAMES},
        "LTRf": np.max(abs(d["front"])),
        "LTRr": np.max(abs(d["rear"])),
        "lift_s": sum(d["dt"][d["lift"]]),
        "outside_s": sum(d["dt"][d["outside"]]),
        "res_Nm": max(abs(d["res"])),
        "error": max(d["error"]),
        "max_nfev": max(d["eval"]),
        "extra_steps": len(rows) - round(2 / dt),
        "peak_r": max(abs(d["r"])),
        "max_slip": max(max(abs(d[n + "k"])) for n in NAMES),
        "min_drive": min(min(d[n + "drive"]) for n in NAMES),
    }
    for axle in ("F", "R"):
        stats[axle + "_min_D"] = min(d[axle + "Lreserve"] + d[axle + "Rreserve"])
    return stats, d


def plot(traces):
    fig, axes = plt.subplots(4, 3, figsize=(14, 10), layout="constrained", sharex=True)
    for col, case in enumerate(("brake", "lift", "boundary")):
        d = traces[case]
        t = d["t"]
        ax = axes[:, col]
        for n in NAMES:
            ax[0].plot(t, d[n], label=n)
            ax[2].plot(t, d[n + "use"], label=n)
            ax[3].plot(t, d[n + "k"], label=n)
        ax[0].set_title(case + " · N [N]")
        ax[1].plot(t, d["req"], label="requested")
        ax[1].plot(t, d["real"], "--", label="realized")
        ax[1].plot(t, d["cap"], ":", label="capacity")
        ax[1].set_ylabel("M [N m]")
        ax[2].set_ylabel("friction utilization")
        ax[3].set_ylabel("slip ratio")
        ax[3].set_xlabel("t [s]")
        for a in ax:
            a.grid(alpha=0.22)
            if d["lift"].any():
                a.axvline(t[d["lift"]][0], ls=":", color="black")
            a.fill_between(
                t,
                0,
                1,
                where=d["boundary"],
                transform=a.get_xaxis_transform(),
                alpha=0.12,
                color="red",
            )
    axes[0, 0].legend(ncol=2, fontsize=8)
    axes[1, 0].legend(fontsize=8)
    fig.savefig(HERE / "los-591-loads.png", dpi=110)
    fig, axes = plt.subplots(4, 3, figsize=(13, 9), layout="constrained", sharex=True)
    for col, case in enumerate(("sine", "drive", "brake")):
        for i, key in enumerate(("front", "rear", "fy", "r")):
            ax = axes[i, col]
            for label in ("off", "0.3", "0.5", "0.7"):
                d = traces[case, label]
                ax.plot(d["t"], d[key], label=label)
            ax.set_ylabel(("LTR front", "LTR rear", "Fy [N]", "r [rad/s]")[i])
            ax.grid(alpha=0.2)
        axes[0, col].set_title(case)
        axes[-1, col].set_xlabel("t [s]")
    axes[0, 0].legend(ncol=2, fontsize=8)
    fig.savefig(HERE / "los-591-share.png", dpi=110)


def main():
    traces = {}
    results = []
    for dt in (0.002, 0.001, 0.005):
        for case in CASES:
            for share in (None, 0.3, 0.5, 0.7):
                stats, data = run(case, dt, share is not None, share or 0.5)
                results.append(stats)
                if dt == 0.002:
                    traces[case, str(share) if share else "off"] = data
                    if share in (None, 0.5):
                        print(case, share, stats["mean_us"], "us", flush=True)
        for case, share, h, mu in (
            ("lift", 1.0, 0.18, 1.3),
            ("boundary", 0.3, 0.20, 0.8),
        ):
            stats, data = run(case, dt, True, share, h, mu)
            results.append(stats)
            if dt == 0.002:
                traces[case] = data
    traces["brake"] = traces["brake", "0.5"]
    with (HERE / "los-591.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=results[0], lineterminator="\n")
        writer.writeheader()
        for row in results:
            writer.writerow(
                {k: f"{v:.9g}" if isinstance(v, float) else v for k, v in row.items()}
            )
    plot(traces)


if __name__ == "__main__":
    main()
