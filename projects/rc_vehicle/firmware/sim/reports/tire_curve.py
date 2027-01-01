"""LOS-582. python -m reports.tire_curve /tmp/traces582 [forward_back.csv]"""

import csv
import math
import sys
import time
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

from simlib import SimParams, VehicleModel
from simlib.lateral import axle_force
from simlib.validation import load_drive_log, rmse
from simlib.vehicle_model import _DYNAMIC_MIN_SPEED

ROOT = Path(__file__).parent
CASES = {"turn": 4500, "lift": 3500, "counter": 3800, "ice": 3800, "slide": 1600}
LABELS = {"turn": "Плавный поворот", "lift": "Сброс и торможение",
          "counter": "Контрруление", "ice": "Контрруление, μ = 0,4",
          "slide": "Заданный снос"}
COLORS = ("#595e68", "#d57821", "#006e86")


class GeometricClamp(VehicleModel):
    """Только контрольный опыт. Тот же Ньютон и atan2, но жёсткий предел."""

    @staticmethod
    def _axle_curve(alpha, stiffness, cap, c):
        raw = stiffness * alpha
        return max(-cap, min(cap, raw)), stiffness if abs(raw) < cap else 0.0


def model(kind, mu):
    cls = GeometricClamp if kind == "atan" else VehicleModel
    return cls(SimParams(tire_mu=mu, tire_shape_c=0 if kind == "old" else 1.5),
               dynamic=True)


def command(case, t):
    if case == "slide":
        return 0.6, 0
    if t < 2000:
        return 0.6, 0
    if case == "turn":
        return 0.6, 0.6 * min(1, (t-2000)/1000, (4500-t)/1000)
    if case == "lift":
        return (0.6 if t < 2500 else 0 if t < 3000 else -0.5), 0.35
    return 0.6, (0.5 if t < 2400 else -0.5 if t < 2800 else 0)


def trace(case, kind, ms):
    m = model(kind, 0.4 if case == "ice" else 0.8)
    s, p = m.state, m.p
    if case == "slide":
        s.v = s.wheel_v = 4
        s.vy = 3.5
    dt = ms/1000
    for t in range(0, CASES[case], ms):
        y, w = s.vy, s.r
        gas, steer = command(case, t)
        o = m.step(dt, gas, steer)
        df, dr = m._lateral_capacity(o.long_accel)
        ff = fr = math.nan
        af = ar = beta = math.nan
        rv = rr = 0.0
        stats = m.lateral_stats
        if stats is not None:
            rv, rr = stats.residual_vy, stats.residual_r
        if s.v >= _DYNAMIC_MIN_SPEED:
            # Только чистая динамика. На малой скорости момент включает
            # проекцию на кинематику, по нему нельзя восстановить силы шин.
            ff = (p.com_b*p.mass*o.lat_accel+p.Iz*o.yaw_accel)/p.wheelbase_L
            fr = p.mass*o.lat_accel-ff
            beta = math.atan2(s.vy, s.v)
            angle = (lambda v: v/s.v) if kind == "old" else (lambda v: math.atan2(v, s.v))
            af = o.delta_rad-angle(s.vy+p.com_a*s.r)
            ar = -angle(s.vy-p.com_b*s.r)
            if kind == "old":
                f, r = np.clip([p.Caf*af, p.Car*ar], [-df, -dr], [df, dr])
                rv = abs(s.vy-y-dt*((f+r)/p.mass-s.v*s.r))
                rr = abs(s.r-w-dt*(p.com_a*f-p.com_b*r)/p.Iz)

        def beyond(alpha, cap, k):
            return int(kind == "curve" and cap > 0 and
                       abs(alpha) > math.tan(math.pi/3)*1.5*cap/k)

        yield dict(time_s=(t+ms)/1000, gas=gas, steer=steer, delta=o.delta_rad,
                   af=af, ar=ar, ff=ff, fr=fr, df=df, dr=dr, beta=beta,
                   yaw=s.r, ay=o.lat_accel, vx=s.v, rv=rv, rr=rr,
                   iterations=stats.iterations if stats else 0, splits=stats.splits if stats else 0,
                   past_f=beyond(af, df, p.Caf), past_r=beyond(ar, dr, p.Car))


def benchmark(kind):
    times = []
    for _ in range(3):
        m = model(kind, 0.8)
        start = time.perf_counter()
        for i in range(1900):
            m.step(0.002, *command("counter", 2*i))
        times.append(time.perf_counter()-start)
    return round(min(times)*1e6/1900, 3)


def write(path, rows):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: f"{v:.8g}" if isinstance(v, float) else v for k, v in row.items()})


def runs(folder):
    summary = []
    plots = {}
    for kind in ("old", "atan", "curve"):
        cost = benchmark(kind)
        for case in CASES:
            for ms in (1, 2, 5):
                rows = list(trace(case, kind, ms))
                write(folder / f"{case}-{kind}-{ms}.csv", rows)
                x = {k: np.array([r[k] for r in rows]) for k in rows[0]}
                if ms == 1:
                    ref = x
                if ms == 2:
                    plots[case, kind] = x
                peaks = {"max_"+k: np.nanmax(abs(x[k])) for k in
                         ("af", "ar", "ff", "fr", "beta", "yaw", "ay", "vx", "rv", "rr", "iterations")}
                errors = {"diff_"+k: np.nanmax(abs(x[k]-ref[k][ms-1::ms]))
                          for k in ("beta", "yaw", "ay", "vx")}
                summary.append(dict(case=case, model=kind, ms=ms, **peaks, **errors,
                                    past_f_s=x["past_f"].sum()*ms/1000,
                                    past_r_s=x["past_r"].sum()*ms/1000,
                                    splits=x["splits"].sum(), us_per_step=cost))
    write(ROOT / "los-582.csv", summary)
    return plots


def plot_runs(plots, cases, name):
    fields = ("af", "ar", "ff", "fr", "beta", "yaw", "ay", "vx")
    labels = ("αf, °", "αr, °", "Fyf, Н", "Fyr, Н", "β, °", "r, рад/с", "ay, м/с²", "vx, м/с")
    fig, axes = plt.subplots(len(fields), len(cases), figsize=(5*len(cases), 14), sharex="col")
    for j, case in enumerate(cases):
        axes[0, j].set_title(LABELS[case])
        for i, key in enumerate(fields):
            ax = axes[i, j]
            for kind, color, ls in zip(("old", "atan", "curve"), COLORS, (":", "--", "-")):
                x = plots[case, kind]
                y = np.degrees(x[key]) if key in ("af", "ar", "beta") else x[key]
                ax.plot(x["time_s"], y, ls, color=color, lw=1.6)
            ax.grid(alpha=0.25)
            ax.set_xlim(0 if case == "slide" else 1.9, CASES[case]/1000)
            if j == 0:
                ax.set_ylabel(labels[i])
        axes[-1, j].set_xlabel("Время, с")
    fig.legend(axes[0, 0].lines, ("Прежняя", "atan2 с отсечкой", "atan2 с плавным пиком"),
               loc="upper center", ncol=3)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig.savefig(ROOT / f"los-582-{name}.png", dpi=125)
    plt.close(fig)


def characteristic():
    fig, axes = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    deg = np.linspace(-60, 60, 1201)
    for frac, color in zip((0, 0.6, 0.95), COLORS):
        cap = 11.76798*math.sqrt(1-frac**2)
        force, slope = np.array([axle_force(a, 60, cap, 1.5) for a in np.radians(deg)]).T
        axes[0].plot(deg, force, label=f"|Fx| / μN = {frac}", color=color)
        peak = math.degrees(math.tan(math.pi/3)*1.5*cap/60)
        axes[0].scatter([-peak, peak], [-cap, cap], color=color)
        axes[1].plot(deg, slope, color=color)
    axes[0].legend()
    axes[0].set_ylabel("Fy, Н")
    axes[1].set_ylabel("dFy/dα, Н/рад")
    axes[1].set_xlabel("Угол увода, °")
    for ax in axes:
        ax.grid(alpha=0.25)
    fig.tight_layout()
    fig.savefig(ROOT / "los-582-force.png", dpi=125)
    plt.close(fig)


def replay(path):
    drive = load_drive_log(path)
    measured = np.genfromtxt(path, names=True, delimiter=",")["ay"] * 9.80665
    for kind in ("old", "atan", "curve"):
        m = model(kind, 0.8)
        out = [m.step(dt, gas, steer) for dt, gas, steer in
               zip(drive["dt"], drive["throttle"], drive["steering"])]
        print(kind, rmse([math.degrees(o.yaw_rate) for o in out], drive["rec"]["yaw_rate_dps"]),
              rmse([o.lat_accel for o in out], measured))


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    directory.mkdir(parents=True, exist_ok=True)
    data = runs(directory)
    characteristic()
    plot_runs(data, ["turn", "lift", "slide"], "turn")
    plot_runs(data, ["counter", "ice"], "counter")
    if len(sys.argv) > 2:
        replay(sys.argv[2])
