"""Reproduce LOS-595 from firmware/sim with python -m reports.hsp_shaft."""

import csv
from pathlib import Path

from simlib.hsp_bench import maneuver

HERE = Path(__file__).parent


def record(m, o):
    z = o.driveline
    w = z.speeds
    row = {
        "v": m.state.v,
        "vy": m.state.vy,
        "yaw": m.state.r,
        "delta": o.delta_rad,
        "motor": w.motor,
        "erpm": w.erpm,
        "s": w.shaft,
        "dF": w.modes[0],
        "dR": w.modes[1],
        "motor_nm": z.motor_nm,
        "shaft_nm": z.shaft_nm,
        "front_nm": z.inputs[0],
        "rear_nm": z.inputs[1],
        "motor_w": z.motor_w,
        "front_w": z.branch_w[0],
        "rear_w": z.branch_w[1],
        "loss_w": z.loss_w,
        "kinetic_j": z.kinetic_j,
        "shaft_error_nm": z.residual,
        "contact_error": o.residual,
        "relative_error": abs(w.mismatch) / max(1, abs(w.shaft)),
    }
    for c in o.contacts:
        for name in ("omega", "vx", "u", "kappa", "fx", "normal", "torque"):
            row[f"{c.patch.name}_{name}"] = getattr(c, name)
    return row


def run(case, road, dt):
    peak = error = balance = 0.0
    steps = 0
    rows = []
    for i, (m, o) in enumerate(maneuver(case, road, dt), 1):
        for _, leaf in o.substeps or ((dt, o),):
            z = leaf.driveline
            peak = max(peak, abs(z.speeds.erpm))
            error = max(error, abs(z.speeds.mismatch) / max(1, abs(z.speeds.shaft)))
            balance = max(balance, z.residual)
            steps += 1
        if i % round(0.02 / dt) == 0:
            rows.append(
                dict(
                    case=case,
                    tire="road" if road else "drift",
                    t=round(i * dt, 4),
                    **record(m, o),
                )
            )
    print(
        case,
        road,
        dt,
        round(m.state.v, 6),
        round(peak, 3),
        steps,
        f"{error:.1e}",
        f"{balance:.1e}",
        flush=True,
    )
    return rows


def plot(data):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(5, 2, figsize=(13, 14), layout="constrained")
    fig.suptitle("HSP 94123   /   синтетический стенд · шаг 2 мс", fontsize=17)

    def series(ax, case, keys, unit, road=False, style="-"):
        rows = [
            r
            for r in data
            if r["case"] == case and r["tire"] == ("road" if road else "drift")
        ]
        for k in keys:
            ax.plot(
                [r["t"] for r in rows],
                [r[k] for r in rows],
                style,
                label=k + (" road" if road else ""),
            )
        ax.set_title(unit, loc="left")
        ax.grid(alpha=0.2)
        ax.legend(ncol=len(keys) if len(keys) > 1 else 2, fontsize=8)

    for i, (keys, unit) in enumerate(
        [
            (["motor", "s"], "Ротор и кардан · рад/с"),
            (["erpm"], "Электрические обороты · об/мин"),
            (["front_nm", "rear_nm"], "Входы редукторов · Н·м"),
            (["front_w", "rear_w", "loss_w"], "Мощность · Вт"),
            (["dF", "dR"], "Дифференциальные моды · рад/с"),
            (["relative_error", "shaft_error_nm"], "Невязки · относительная и Н·м"),
            (["v", "vy"], "Скорости кузова · м/с"),
            (["yaw"], "Рыскание · рад/с"),
            (["FL_kappa", "FR_kappa", "RL_kappa", "RR_kappa"], "Скольжение · доля"),
            (["FL_fx", "FR_fx", "RL_fx", "RR_fx"], "Продольная сила · Н"),
        ]
    ):
        ax = axes.flat[i]
        case = "cycle" if i < 2 else "circle" if i < 4 else "recovery"
        series(ax, case, keys, case + " / " + unit)
        if i in (6, 7):
            series(ax, case, keys, case + " / " + unit, True, "--")
        if i >= 8:
            ax.set_xlabel("Время · с")
    fig.savefig(HERE / "los-595.png", dpi=120)


if __name__ == "__main__":
    data = []
    for case in ("circle", "recovery", "smooth", "cycle"):
        for road in [False, True] if case in ("circle", "recovery") else [False]:
            for dt in (
                [0.002]
                if case in ("circle", "cycle") or road
                else [0.0005, 0.001, 0.002, 0.005]
            ):
                rows = run(case, road, dt)
                if dt == 0.002:
                    data.extend(rows)
    with (HERE / "los-595.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=data[0], lineterminator="\n")
        writer.writeheader()
        for row in data:
            writer.writerow(
                {k: f"{x:.8g}" if isinstance(x, float) else x for k, x in row.items()}
            )
    plot(data)
