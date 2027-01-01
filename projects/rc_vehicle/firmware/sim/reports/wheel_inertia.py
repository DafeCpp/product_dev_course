"""LOS-583. Из firmware/sim: python -m reports.wheel_inertia."""

import csv
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from simlib import SimParams, VehicleModel

ROOT = Path(__file__).parent
J, R = 0.00048, 0.04
EPS = 1e-8  # м/с, только классификация механического скольжения


def command(case, t_ms):
    if case == "launch":
        return float(t_ms < 2000), 0
    if case == "reverse":
        return (1 if t_ms < 1500 else -1 if t_ms < 4000 else 0), 0
    if t_ms < 2000:
        return 0.5, 0
    return float(t_ms < 2750), 0.35 if case == "left" else -0.35


def run(case, mu, factor, ms):
    p = SimParams(tire_mu=mu, wheel_radius_m=R, wheel_inertia_eq_kg_m2=J*factor)
    m = VehicleModel(p, dynamic=True)
    s = m.state
    dt = ms / 1000
    rows = []
    end = 3750 if case in ("left", "right") else 5000
    for t in range(0, end, ms):
        gas, steer = command(case, t)
        v, u, q = s.v, s.wheel_v, s.r*s.vy
        out = m.step(dt, gas, steer)
        fx = p.mass * out.long_accel
        alpha = (s.wheel_v - u) / (dt * R)
        # Для прежней ветки — эквивалент запроса до контакта, без физического J.
        torque = p.mass * R * (s.accel - p.drag_coeff * (s.wheel_v if factor else u))
        linear = p.mass * (s.v - v - q*dt) - fx*dt
        angular = J*factor * alpha*dt - (torque - R*fx)*dt
        cf, cr = m._lateral_capacity(out.long_accel)
        rows.append(((t+ms)/1000, gas, torque, fx, s.v, s.wheel_v, out.slip_ratio,
                     s.wheel_v-s.v, alpha, cf, cr, s.r, linear, angular, s.x))
    return np.array(rows).T


def metrics(a, case, factor, ms):
    t, _, _, _, v, u, slip, delta, _, _, _, _, linear, angular, x = a

    def first(mask):
        indices = np.flatnonzero(mask)
        return t[indices[0]] if indices.size else None

    sliding = abs(delta) > EPS
    start = first(sliding)
    recover = first(~sliding & (t > start)) if start is not None else None
    zero_u = zero_v = distance = None
    if case == "reverse":
        zero_u = first((t > 1.5) & (u <= 0))
        zero_v = first((t > 1.5) & (v <= 0))
        if zero_v is not None:
            distance = x[np.searchsorted(t, zero_v)] - x[1500//ms-1]
    return (start, sliding.sum()*ms/1000, first(slip != 0), abs(delta).max(),
            abs(slip).max(), abs(u).max(), first(u >= 4), recover, zero_u, zero_v, distance,
            abs(linear).max(), abs(angular).max() if factor else None)


def plot(mu, traces):
    labels = ["Газ", "T, Н·м", "Fx, Н", "v, м/с", "u, м/с", "Slip ratio",
              "u − v, м/с", "α, рад/с²", "Fy max, Н", "r, рад/с"]
    fig, axes = plt.subplots(len(labels), 3, figsize=(13, 16), sharex="col")
    for col, (case, title) in enumerate(zip(("launch", "reverse", "left"),
                                           ("Старт и выбег", "Реверс", "Поворот"))):
        axes[0, col].set_title(title)
        axes[-1, col].set_xlabel("Время, с")
        for factor, name, color, style in [(0, "Прежняя модель", "#be542e", "-"),
                                           (1, "J = 0,00048 кг·м²", "#006e86", "--")]:
            a = traces[case, factor]
            # При развесовке и приводе 50/50 резервы обеих осей совпадают.
            for i, index in enumerate((1, 2, 3, 4, 5, 6, 7, 8, 9, 11)):
                ax = axes[i, col]
                ax.plot(a[0], a[index], style, lw=1.6, color=color, label=name)
                ax.set_xlim(0, a[0, -1])
                ax.grid(alpha=0.2)
                if col == 0:
                    ax.set_ylabel(labels[i])
        for sign in (-1, 1):
            axes[2, col].axhline(sign*mu*3*9.80665, color="gray", ls=":", lw=1)
    fig.suptitle(f"Вращение колёс   •   μ = {mu}   •   Шаг 2 мс", weight="bold")
    fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="upper center", ncol=2,
               frameon=False, bbox_to_anchor=(0.5, 0.97))
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(ROOT / f"los-583-mu{round(mu*10)}.png", dpi=125)
    plt.close(fig)


def main():
    with (ROOT / "los-583.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow("mu case J_factor dt_ms slide_start_s slide_total_s signal_start_s "
                        "peak_delta_m_s peak_slip peak_u_m_s u4_s regrip_s zero_u_s zero_v_s "
                        "braking_m linear_error_Ns angular_error_Nms".split())
        for mu in (0.4, 0.9):
            traces = {}
            for case in ("launch", "reverse", "left", "right"):
                for factor in ((0, 0.5, 1, 2) if case == "launch" else (0, 1)):
                    for ms in (1, 2, 5):
                        a = run(case, mu, factor, ms)
                        assert np.isfinite(a).all()
                        if ms == 2:
                            traces[case, factor] = a
                        values = metrics(a, case, factor, ms)
                        writer.writerow([mu, case, factor, ms, *[
                            "NA" if value is None else f"{value:.8g}" for value in values]])
            plot(mu, traces)


if __name__ == "__main__":
    main()
