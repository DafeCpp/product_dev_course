"""LOS-582. Неявный шаг боковой динамики при фиксированных vx и резервах осей."""

import math
from dataclasses import dataclass

from .sim_params import SimParams

_MAX_ITER = 12
_MAX_DEPTH = 4
_TOL = 1e-10  # м/с для vy, рад/с для r


def axle_force(alpha: float, stiffness: float, cap: float, c: float) -> tuple[float, float]:
    """Fy [Н] и dFy/dα [Н/рад], амплитуда cap уже учитывает Fx."""
    if cap == 0 or stiffness == 0:
        return 0.0, 0.0
    angle = math.atan2(stiffness * alpha, c * cap)
    # d atan(x)/dx = cos²(atan(x)). После пика cos(C·angle) отрицателен.
    return (cap * math.sin(c * angle),
            stiffness * math.cos(c * angle) * math.cos(angle)**2)


@dataclass
class Diagnostics:
    iterations: int = 0
    splits: int = 0
    residual_vy: float = 0.0
    residual_r: float = 0.0


def solve(p: SimParams, dt: float, vx: float, vy0: float, r0: float,
          delta: float, gravity: float, caps: tuple[float, float],
          stats: Diagnostics, curve=axle_force) -> tuple[float, float, float]:
    """Вернуть vy, r и среднюю specific force ay. Состояние машины не меняется."""
    a, b = p.com_a, p.com_b

    def axle(y, steer, stiffness, cap):
        alpha = steer - math.atan2(y, vx)
        force, slope = curve(alpha, stiffness, cap, p.tire_shape_c)
        return force, -slope * vx / (vx*vx + y*y)

    def advance(h, y0, w0, depth):
        def evaluate(y, w):
            f, df = axle(y + a*w, delta, p.Caf, caps[0])
            r, dr = axle(y - b*w, 0.0, p.Car, caps[1])
            ay = (f + r) / p.mass
            ry = y - y0 - h * (ay + gravity - vx*w)
            rw = w - w0 - h * (a*f - b*r) / p.Iz
            return ry, rw, ay, df, dr

        y, w = y0, w0
        result = evaluate(y, w)
        for iteration in range(_MAX_ITER + 1):
            ry, rw, ay, df, dr = result
            error = max(abs(ry), abs(rw))
            if abs(ry) <= _TOL and abs(rw) <= _TOL:
                stats.residual_vy = max(stats.residual_vy, abs(ry))
                stats.residual_r = max(stats.residual_r, abs(rw))
                return y, w, ay
            if iteration == _MAX_ITER:
                break
            stats.iterations += 1
            cross = a*df - b*dr
            j11 = 1 - h * (df + dr) / p.mass
            j12 = h * (vx - cross / p.mass)
            j21 = -h * cross / p.Iz
            j22 = 1 - h * (a*a*df + b*b*dr) / p.Iz
            det = j11*j22 - j12*j21
            if not math.isfinite(det) or abs(det) < 1e-12:
                break
            dy = (j12*rw - j22*ry) / det
            dw = (j21*ry - j11*rw) / det
            scale = 1.0
            for _ in range(9):
                trial = evaluate(y + scale*dy, w + scale*dw)
                if max(abs(trial[0]), abs(trial[1])) < error:
                    y, w = y + scale*dy, w + scale*dw
                    result = trial
                    break
                scale *= 0.5
            else:
                break

        if depth >= _MAX_DEPTH:
            raise RuntimeError(f"LOS-582: боковой шаг не сошёлся, dt={h}, R={result[:2]}")
        stats.splits += 1
        ym, wm, first = advance(h/2, y0, w0, depth+1)
        y, w, second = advance(h/2, ym, wm, depth+1)
        return y, w, (first + second) / 2

    return advance(dt, vy0, r0, 0)
