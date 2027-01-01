"""LOS-587. Воспроизведение применённых команд LOS-213 на сетке 500 Гц."""

import csv
import math
from dataclasses import dataclass

import numpy as np

from .profiles import get_profile
from .validation import rmse
from .vehicle_model import VehicleModel

TICK_MS = 2
CHANNELS = ("yaw_dps", "ax_ms2", "ay_ms2", "speed_ekf_ms")
_COLUMNS = ("ts_ms", "throttle", "steering", "yaw_rate_dps", "ax", "ay", "speed_ms")


@dataclass(frozen=True)
class Ride:
    time_ms: np.ndarray
    applied: np.ndarray
    measured: np.ndarray


def read_los213(path) -> Ride:
    """Только июльская схема до LOS-222. Фиксированные знаки, без эвристик."""
    with open(path, newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if not set(_COLUMNS).issubset(reader.fieldnames or ()):
            raise ValueError("Отсутствуют каналы LOS-213")
        try:
            rows = np.array([[float(row[k]) for k in _COLUMNS] for row in reader])
        except (ValueError, TypeError) as exc:
            raise ValueError("Пропуск в телеметрии LOS-213") from exc
    if len(rows) < 2 or not np.isfinite(rows).all():
        raise ValueError("Нужны конечные данные минимум двух кадров")
    t, gas, steer, yaw, ax, ay, speed = rows.T
    if (np.any(t != np.floor(t)) or np.any(np.diff(t) <= 0)
            or np.any(np.diff(t) > 20)):
        raise ValueError("Нарушена сетка ts_ms LOS-213")
    if np.max(abs(rows[:, 1:3])) > 1:
        raise ValueError("Команда вне диапазона")
    return Ride((t-t[0]).astype(np.int64), np.column_stack((gas, steer)),
                np.column_stack((-yaw, -ax*9.80665, ay*9.80665, speed)))


def replay(ride: Ride, physics_hz: int, delay_ms: int = 0) -> np.ndarray:
    """Один выход на исходную строку. До первой команды вход нейтрален."""
    if physics_hz not in (500, 2000) or delay_ms < 0:
        raise ValueError("Ожидается 500 или 2000 Гц и неотрицательная задержка")
    model = VehicleModel(get_profile("default"), dynamic=True)
    starts = np.arange(0, ride.time_ms[-1] // TICK_MS * TICK_MS, TICK_MS)
    indices = np.searchsorted(ride.time_ms, starts-delay_ms, side="right") - 1
    predictions = np.zeros((len(starts)+1, len(CHANNELS)))
    for tick, index in enumerate(indices, start=1):
        gas, steer = ride.applied[index] if index >= 0 else (0.0, 0.0)
        for _ in range(physics_hz // 500):
            out = model.step(1/physics_hz, gas, steer)
        predictions[tick] = (math.degrees(out.yaw_rate), out.long_accel, out.lat_accel,
                             math.hypot(out.speed, model.state.vy))
    return predictions[ride.time_ms // TICK_MS]


def metrics(pred, measured):
    """RMSE и максимум модуля ошибки каждого канала на исходных метках."""
    if pred.shape != measured.shape or not np.isfinite(pred).all():
        raise ValueError("Некорректный результат прогона")
    return [(rmse(a, b), float(np.max(abs(a-b)))) for a, b in zip(pred.T, measured.T)]
