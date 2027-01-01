"""Два взаимоисключающих входа VESC 6.06 и отдельные часы приложения PPM."""

import math
from dataclasses import dataclass, replace

from .battery import Battery
from .foc import OperatingPoint, drive_limit, operating_point
from .vesc_config import VescConfig

_PWM_US = 20_000
_APP_US = 2_000
_SAFE_CYCLES = 50


def _deadband(value: float, width: float) -> float:
    return math.copysign(max(0, abs(value) - width) / (1 - width), value)


def pulse_us(c: VescConfig, throttle: float) -> int:
    """ESP32 MotorConfig → ширина импульса, как uint16_t в прошивке."""
    if not math.isfinite(throttle):
        return c.neutral_us
    value = max(-1, min(1, -throttle if c.reversed else throttle))
    value = _deadband(value, c.deadband)
    span = c.max_us - c.neutral_us if value >= 0 else c.neutral_us - c.min_us
    return int(c.neutral_us + value * span)


def decode(c: VescConfig, pulse: int) -> float:
    span = (c.ppm_end_us - c.ppm_center_us if pulse >= c.ppm_center_us
            else c.ppm_center_us - c.ppm_start_us)
    value = _deadband(max(-1, min(1, (pulse - c.ppm_center_us) / span)), c.hyst)
    curve = c.curve if value >= 0 else c.brake_curve
    # utils_throttle_curve, exponential (mode 0).
    x = abs(value)
    return math.copysign(1 - (1-x)**(1+curve) if curve >= 0 else x**(1-curve), value)


@dataclass(frozen=True)
class Request:
    mode: str
    amps: float = 0.0
    brake: bool = False
    erpm_limited: bool = False


class Ppm:
    """CURRENT_BRAKE_REV_HYST, локальный ESC без CAN и traction control."""

    def __init__(self, config: VescConfig):
        self.c = config
        self.ramped = 0.0
        self.idle_count = 0
        self.force_brake = True
        self.did_idle_once = 0

    def update(self, pulse: int, erpm: float) -> Request:
        c = self.c
        target = decode(c, pulse)
        ramp = c.ramp_pos_s if abs(target) > abs(self.ramped) else c.ramp_neg_s
        if ramp > 0.01:
            step = _APP_US / 1e6 / ramp
            self.ramped += max(-step, min(step, target - self.ramped))
        else:
            self.ramped = target
        value = self.ramped
        threshold = c.direction_erpm
        if self.force_brake and erpm < 0.8 * threshold:
            self.force_brake = False
            self.did_idle_once = 0
        elif not self.force_brake and erpm > 1.2 * threshold:
            self.force_brake = True
            self.did_idle_once = 0

        # Считаются последовательные проходы приложения, включая удержание
        # принятого импульса. После разрешения газ не сбрасывает счётчик.
        if c.safe_start and self.idle_count < _SAFE_CYCLES:
            self.idle_count = self.idle_count + 1 if abs(value) < 0.001 else 0
            if self.idle_count < _SAFE_CYCLES:
                return Request("safe_start")

        brake_max = c.brake_a * c.brake_scale
        drive_max = drive_limit(c, erpm)

        def signed(mode: str, driving: bool) -> Request:
            amps = value * (drive_max if driving else brake_max)
            limited = driving and abs(erpm) > c.max_erpm * c.erpm_start
            return Request(mode, amps, erpm_limited=limited)

        if c.ppm_mode == "CURRENT" and value:
            return signed("current", value * erpm >= 0)
        if c.ppm_mode == "CURRENT_NOREV_BRAKE" and value:
            if value < 0:
                return Request("brake", -value * brake_max, True)
            return signed("forward", erpm >= 0)
        if value == 0:
            if self.did_idle_once == 1 and not self.force_brake:
                self.did_idle_once = 2
            return Request("coast")
        if value > 0:
            if erpm > -threshold:
                self.did_idle_once = 0
            return signed("forward", erpm >= 0)

        if not self.force_brake:
            if erpm > -threshold:
                if self.did_idle_once != 2:
                    self.did_idle_once = 1
            elif self.did_idle_once != 1:
                self.did_idle_once = 2
            if self.did_idle_once == 2:
                return Request("reverse", value * brake_max)
        mode = "brake" if self.force_brake else "wait_neutral"
        return Request(mode, -value * brake_max, True)


class VescDrive:
    def __init__(self, config: VescConfig, battery: Battery | None = None):
        self.initial_battery = self.battery = battery
        self.c = config
        self.ppm = Ppm(config)
        self.ppm_connected = True
        self.pulse: int | None = None
        self.time_us = 0
        self._received: int | None = None
        self._fault = False
        self.request = Request("disarmed")
        self.last: OperatingPoint | None = None
        self._motor_sum = self._input_sum = self._iq_sum = self._duration = 0.0

    def command(self, amps: float, *, brake: bool = False) -> None:
        """COMM_SET_CURRENT или COMM_SET_CURRENT_BRAKE, в амперах."""
        if self.c.source != "bench" or not math.isfinite(amps):
            raise ValueError("Для команды тока нужен bench и конечный ток")
        if not self._fault:
            self._received = self.time_us
            self.request = Request("brake" if brake else "current", amps, brake)

    def set_fault(self, active: bool) -> None:
        self._fault = active
        self._received = None
        self.pulse = None
        self.ppm = Ppm(self.c)
        self.request = Request("fault" if active else "disarmed")

    def _input(self, throttle: float, erpm: float) -> int:
        """Обработать событие один раз и вернуть время следующего события."""
        c, now = self.c, self.time_us
        pwm = c.source == "vesc_pwm"
        if self._fault:
            return now + _PWM_US
        if pwm and now % _PWM_US == 0 and self.ppm_connected:
            self.pulse = pulse_us(c, throttle)
            self._received = now
        next_event = now + _APP_US - now % _APP_US
        if self._received is None:
            return next_event
        timeout = c.ppm_timeout_ms if pwm else c.bench_timeout_ms
        expires = self._received + timeout*1000
        if now >= expires:
            self._received = None
            self.pulse = None
            self.ppm = Ppm(c)
            amps = c.ppm_timeout_brake_a if pwm else c.bench_timeout_brake_a
            self.request = Request("timeout", amps, True)
            return next_event
        if pwm and now % _APP_US == 0:
            self.request = self.ppm.update(self.pulse, erpm)
        return min(next_event, expires)

    def step(self, dt: float, throttle: float, wheel_rad_s: float, inertia: float) -> float:
        """Средний момент за один механический шаг при замороженной ω."""
        c = self.c
        if c.source == "bench" and throttle != 0:
            raise ValueError("В bench подавайте только command(), throttle должен быть 0")
        duration = round(dt * 1e6)
        if duration <= 0 or abs(duration - dt*1e6) > 1e-6:
            raise ValueError("Для VESC нужен целый положительный шаг в мкс")
        end = self.time_us + duration
        erpm = wheel_rad_s * c.gear_ratio * c.pole_pairs * 30 / math.pi
        # Тормоз не может самостоятельно протащить свободные колёса через ноль.
        kt = 1.5 * c.pole_pairs * c.flux_wb
        stop = abs(wheel_rad_s) * inertia * c.efficiency / (dt * c.gear_ratio * kt)
        impulse = 0.0
        while self.time_us < end:
            until = min(end, self._input(throttle, erpm))
            span = until - self.time_us
            bus = self.battery.parameters(c) if self.battery else c
            point = operating_point(bus, wheel_rad_s, self.request.amps,
                                    brake=self.request.brake, stop_a=stop)
            if self.request.erpm_limited and "erpm" not in point.limits:
                point = replace(point, limits=("erpm", *point.limits))
            if self.battery:
                self.battery = self.battery.advance(point.ibat, span * 1e-6)
            self.last = point
            impulse += span * point.wheel_nm
            self._motor_sum += span * math.copysign(abs(point.iq_actual), point.vq*point.iq_actual)
            self._input_sum += span * point.ibat
            self._iq_sum += span * point.iq_actual
            self._duration += span
            self.time_us = until
        return impulse / duration

    def read_values(self) -> dict[str, int]:
        """Поля COMM_GET_VALUES в целочисленных единицах протокола, без UART."""
        p = self.last
        if not self._duration or p is None:
            raise ValueError("Нет новых отсчётов")
        values = dict(motor_ca=int(100*self._motor_sum/self._duration),
                      input_ca=int(100*self._input_sum/self._duration),
                      id_ca=0, iq_ca=int(100*self._iq_sum/self._duration),
                      duty_milli=int(1000*p.duty), erpm=int(p.erpm),
                      voltage_dv=int(10*p.vbus))
        self._motor_sum = self._input_sum = self._iq_sum = self._duration = 0.0
        return values
