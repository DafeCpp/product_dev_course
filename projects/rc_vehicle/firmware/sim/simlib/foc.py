"""Стационарный замкнутый контур PMSM, id = 0, амплитудные dq-величины."""

import math
from dataclasses import dataclass

from .vesc_config import VescConfig


@dataclass(frozen=True)
class OperatingPoint:
    rpm: float
    erpm: float
    eq: float
    iq_requested: float
    iq_actual: float
    vd: float
    vq: float
    ibat: float
    vbus: float
    duty: float
    motor_nm: float
    wheel_nm: float
    shaft_w: float
    copper_w: float
    gear_loss_w: float
    battery_loss_w: float
    balance_w: float
    limits: tuple[str, ...]


def battery_limits(c: VescConfig) -> tuple[float, float]:
    """Допустимые мощности DC [Вт]. Подставляем Vbus = Voc − Rbat·I
    в линейные участки отсечек по напряжению. Для разряда берём
    устойчивую ветвь до вершины параболы мощности.
    """
    r = c.battery_ohm
    out = min(c.discharge_a, c.discharge_a * max(0, c.voc_v - c.cut_end_v)
              / (c.cut_start_v - c.cut_end_v + r*c.discharge_a))
    if r:
        out = min(out, c.voc_v / (2*r))
    charge = min(c.charge_a, c.charge_a * max(0, c.regen_end_v - c.voc_v)
                 / (c.regen_end_v - c.regen_start_v + r*c.charge_a))
    return -charge * (c.voc_v + r*charge), out * (c.voc_v - r*out)


def drive_limit(c: VescConfig, erpm: float) -> float:
    fraction = (1 - abs(erpm)/c.max_erpm) / (1 - c.erpm_start)
    return c.drive_a * c.drive_scale * max(0, min(1, fraction))


def operating_point(c: VescConfig, wheel_rad_s: float, request_a: float,
                    *, brake: bool = False, stop_a: float = math.inf) -> OperatingPoint:
    """Ограничить ток до вычисления момента. brake задаёт модуль тока,
    при прямой команде знак тока сохраняется даже при пересечении нуля.
    """
    omega = c.gear_ratio * wheel_rad_s
    rpm = omega * 30 / math.pi
    erpm = rpm * c.pole_pairs
    electrical = omega * c.pole_pairs
    eq = electrical * c.flux_wb
    rs = c.resistance_ohm
    flags = []
    if brake:
        request_a = -math.copysign(abs(request_a), omega) if omega else 0.0
    sign = math.copysign(1, request_a)
    x = abs(request_a)

    def limit(bound: float, reason: str) -> None:
        nonlocal x
        if x > bound:
            flags.append(reason)
            x = bound

    if brake or omega * request_a < 0:
        limit(c.brake_a * c.brake_scale, "brake_current")
        if brake:
            limit(stop_a, "stop")
    else:
        maximum = c.drive_a * c.drive_scale
        limit(maximum, "motor_current")
        limit(drive_limit(c, erpm), "erpm")

    # Pdc = 1.5·x·(Rs·x + sign·Eq). Решаем ограничение на x ≥ 0.
    # При торможении мощность имеет минимум, поэтому простая бисекция
    # от нуля по всем ограничениям могла бы потерять режим потерь в меди.
    e = sign * eq
    low, high = battery_limits(c)
    if c.power_w < high:
        high, reason = c.power_w, "power"
    else:
        reason = "undervoltage" if high < c.discharge_a * (c.voc_v - c.battery_ohm*c.discharge_a) else "discharge"
    if 1.5*x*(rs*x + e) > high:
        root = math.sqrt(e*e + 4*rs*high/1.5)
        limit(2*high/1.5/(root+e) if e > 0 else (root-e)/(2*rs), reason)
    if 1.5*x*(rs*x + e) < low:
        root = math.sqrt(max(0, e*e + 4*rs*low/1.5))
        limit(-2*low/1.5/(root-e), "charge")

    def electrical_state(amps: float):
        iq = sign * amps
        vd = -electrical * c.inductance_h * iq
        vq = rs * iq + eq
        power = 1.5 * iq * vq
        disc = c.voc_v**2 - 4*c.battery_ohm*power
        bus = (c.voc_v + math.sqrt(max(0, disc))) / 2
        duty = math.copysign(math.sqrt(3)*math.hypot(vd, vq)/bus, vq)
        return vd, vq, power/bus, bus, duty

    # При нулевой команде выход разомкнут. За пределом напряжения
    # ослабление поля и неконтролируемое выпрямление не моделируются.
    if x and abs(electrical_state(x)[4]) > c.modulation:
        flags.append("voltage")
        left, right = 0.0, x
        for _ in range(40):
            mid = (left + right) / 2
            vd, vq, ib, bus, duty = electrical_state(mid)
            if abs(duty) <= c.modulation and ib*bus >= low:
                left = mid
            else:
                right = mid
        x = left
    iq = sign * x
    vd, vq, ibat, bus, duty = electrical_state(x)
    if not x:
        vd = vq = duty = 0.0
    torque = 1.5 * c.pole_pairs * c.flux_wb * iq
    shaft = torque * omega
    copper = 1.5 * rs * iq**2
    wheel = torque * c.gear_ratio * (c.efficiency if shaft >= 0 else 1/c.efficiency)
    gear_loss = shaft - wheel*wheel_rad_s
    bat_loss = c.battery_ohm * ibat**2
    residual = c.voc_v*ibat - bat_loss - copper - gear_loss - wheel*wheel_rad_s
    return OperatingPoint(rpm, erpm, eq, request_a, iq, vd, vq, ibat, bus, duty,
                          torque, wheel, shaft, copper, gear_loss, bat_loss,
                          residual, tuple(flags))
