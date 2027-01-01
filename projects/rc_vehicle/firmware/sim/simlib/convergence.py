"""LOS-586. Из firmware/sim: python -m reports.convergence"""

import math

import numpy as np

from .sim_params import SimParams
from .vehicle_model import VehicleModel, _DYNAMIC_MIN_SPEED, _KINEMATIC_MAX_SPEED

REFERENCE = 16_000
RATES = (500, 1000, 2000, 4000)
# Конец интервала [мс], газ, руль. Команды меняются на границах всех сеток.
PROGRAMS = {
    "snake": ((1200, 0.65, 0), (1600, 0.65, 0.6), (2000, 0.65, -0.6), (3000, -0.4, 0)),
    "slow": ((2000, 0.5, 0.6), (5000, -0.3, 0.6)),
    "spin": ((600, 1, 0), (1200, 0, 0), (2000, -0.45, 0)),
}
CASES = [(case, mu) for case in PROGRAMS for mu in (0.0, 0.7)]


def simulate(case, mu, hz):
    """Каждая строка — конец шага. Отсчёт в t=0 одинаков и опущен."""
    p = SimParams(tire_mu=mu, max_accel=12 if case == "spin" else 8)
    car = VehicleModel(p, dynamic=True)
    s = car.state
    rows = []
    for end_ms, throttle, steering in PROGRAMS[case]:
        end, remainder = divmod(end_ms * hz, 1000)
        if remainder:
            raise ValueError("Команда вне сетки")
        for _ in range(len(rows), end):
            out = car.step(1/hz, throttle, steering)
            rows.append((s.x, s.y, out.speed, out.yaw_rate, out.lat_accel,
                         math.atan2(s.vy, s.v) if s.v >= _DYNAMIC_MIN_SPEED else 0,
                         out.slip_ratio))
    return np.asarray(rows)


def errors(rows, ref):
    """Максимумы ошибок и средние модули ошибок r и ay на всех узлах более грубой сетки."""
    stride, remainder = divmod(len(ref), len(rows))
    if remainder:
        raise ValueError("Несовместимые сетки")
    dx, dy, dv, dr, day = (rows[:, :5] - ref[stride-1::stride, :5]).T
    return np.array([np.hypot(dx, dy).max(), abs(dv).max(), abs(dr).max(), abs(day).max(),
                     abs(dr).mean(), abs(day).mean()])


def events(rows, hz):
    """Время конца первого шага после пересечения [с], без интерполяции."""
    result = {}
    speed = rows[:, 2]
    for key, threshold in (("kin", _KINEMATIC_MAX_SPEED), ("mark", 0.3),
                           ("dyn", _DYNAMIC_MIN_SPEED)):
        above = speed >= threshold if key == "dyn" else speed > threshold
        changes = np.diff(above.astype(int), prepend=0)
        for direction, sign in (("up", 1), ("down", -1)):
            for i, index in enumerate(np.flatnonzero(changes == sign), 1):
                result[f"{key}_{direction}_{i}"] = (index+1)/hz
    spinning = abs(rows[:, 6]) > 1e-8
    for i, index in enumerate(np.flatnonzero(np.diff(spinning.astype(int), prepend=0)), 1):
        result[f"slip_{i}"] = (index+1)/hz
    return result
