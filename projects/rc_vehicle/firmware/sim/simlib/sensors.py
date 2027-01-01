"""Синтез СЫРЫХ сенсоров из состояния модели — в единицах прошивки.

accel — g, gyro — dps, mag — мГс. Ориентация IMU относительно корпуса задаётся
SimParams.imu_pitch_deg/imu_roll_deg. Точные СК-конвенции валидируются в FW-S2.6.
"""

import math
from dataclasses import dataclass, replace

import numpy as np

from .frame import SensorFrame
from .sim_params import SimParams
from .vehicle_model import StepOutput


@dataclass(frozen=True)
class RoadExcitation:
    """Один отсчёт дорожного возбуждения в СК корпуса."""

    accel_g: tuple[float, float, float]
    gyro_dps: tuple[float, float, float]
    attitude_rad: tuple[float, float]


class _Ar2Resonator:
    """Стабильный AR(2)-резонатор с единичной стационарной дисперсией."""

    def __init__(self, rng: np.random.Generator):
        self._rng = rng
        self._y1 = 0.0
        self._y2 = 0.0

    def step(self, dt_s: float, frequency_hz: float,
             damping: float) -> tuple[float, float]:
        if dt_s <= 0.0 or frequency_hz <= 0.0:
            return 0.0, 0.0
        damping = min(max(damping, 1.0e-4), 0.9999)
        omega = 2.0 * math.pi * frequency_hz
        radius = math.exp(-damping * omega * dt_s)
        angle = omega * math.sqrt(1.0 - damping * damping) * dt_s
        a1 = 2.0 * radius * math.cos(angle)
        a2 = -(radius * radius)

        # Yule-Walker: подобрать дисперсию innovation так, чтобы Var(y)=1.
        innovation_var = (
            1.0 - a2 * a2
            - a1 * a1 * (1.0 + a2) / (1.0 - a2)
        )
        innovation = math.sqrt(max(innovation_var, 0.0)) * self._rng.normal()
        previous = self._y1
        y = a1 * previous + a2 * self._y2 + innovation
        self._y2, self._y1 = self._y1, y
        # Нормированная первая разность — coherent angular-rate для угла y.
        lag1_corr = a1 / (1.0 - a2)
        delta_sd = math.sqrt(max(2.0 * (1.0 - lag1_corr), 1.0e-12))
        return y, (y - previous) / delta_sd


class RoadNoiseModel:
    """Детерминированная скоростезависимая модель тряски дороги.

    Отдельные RNG-потоки не дают добавлению нового канала менять уже
    существующие последовательности. Новый экземпляр с тем же seed полностью
    воспроизводит прогон.
    """

    def __init__(self, params: SimParams, seed: int = 0):
        self.p = params
        streams = np.random.SeedSequence(seed).spawn(5)
        self._accel_rng = [np.random.default_rng(s) for s in streams[:3]]
        self._roll = _Ar2Resonator(np.random.default_rng(streams[3]))
        self._pitch = _Ar2Resonator(np.random.default_rng(streams[4]))

    def accel_noise(self):
        # Stationary noise floor only. Skip speed-dependent shake and AR(2).
        sigma = (self.p.road_ax_sigma_0_g, self.p.road_ay_sigma_0_g, self.p.road_az_sigma_0_g)
        return [rng.normal(0., max(0., sd)) for rng, sd in zip(self._accel_rng, sigma)]

    @staticmethod
    def _sigma(base: float, slope: float, speed_ms: float) -> float:
        return max(0.0, base + slope * abs(speed_ms))

    def sample(self, speed_ms: float, dt_ms: float) -> RoadExcitation:
        p = self.p
        accel_sigmas = (
            self._sigma(p.road_ax_sigma_0_g, p.road_ax_sigma_per_ms, speed_ms),
            self._sigma(p.road_ay_sigma_0_g, p.road_ay_sigma_per_ms, speed_ms),
            self._sigma(p.road_az_sigma_0_g, p.road_az_sigma_per_ms, speed_ms),
        )
        accel = tuple(float(rng.normal(0.0, sigma))
                      for rng, sigma in zip(self._accel_rng, accel_sigmas))

        dt_s = dt_ms / 1000.0
        roll_sigma = self._sigma(
            p.road_roll_rate_sigma_0_dps,
            p.road_roll_rate_sigma_per_ms,
            speed_ms)
        pitch_sigma = self._sigma(
            p.road_pitch_rate_sigma_0_dps,
            p.road_pitch_rate_sigma_per_ms,
            speed_ms)
        roll_angle, roll_rate = self._roll.step(
            dt_s, p.road_roll_frequency_hz, p.road_attitude_damping)
        pitch_angle, pitch_rate = self._pitch.step(
            dt_s, p.road_pitch_frequency_hz, p.road_attitude_damping)
        gyro = (roll_sigma * roll_rate, pitch_sigma * pitch_rate, 0.0)
        # Для гармонического возбуждения sigma(rate) ~= omega * sigma(angle).
        def angle_rad(rate_sigma: float, frequency_hz: float,
                      normalized_angle: float) -> float:
            if frequency_hz <= 0.0:
                return 0.0
            return (math.radians(rate_sigma) / (2.0 * math.pi * frequency_hz)
                    * normalized_angle)

        attitude = (
            angle_rad(roll_sigma, p.road_roll_frequency_hz, roll_angle),
            angle_rad(pitch_sigma, p.road_pitch_frequency_hz, pitch_angle),
        )
        return RoadExcitation(
            accel, tuple(float(v) for v in gyro),
            tuple(float(v) for v in attitude))


def _road_rot(attitude_rad: tuple[float, float] | None) -> np.ndarray:
    """Ротация текущей road-attitude (roll, pitch) относительно level body."""
    if attitude_rad is None:
        return np.eye(3)
    roll, pitch = attitude_rad
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    return np.array([
        [cp, 0.0, sp],
        [sr * sp, cr, -sr * cp],
        [-cr * sp, sr, cr * cp],
    ])


def _mount_rot(p: SimParams) -> np.ndarray:
    """Матрица ориентации IMU (pitch вокруг Y, roll вокруг X)."""
    cp, sp = math.cos(math.radians(p.imu_pitch_deg)), math.sin(
        math.radians(p.imu_pitch_deg))
    cr, sr = math.cos(math.radians(p.imu_roll_deg)), math.sin(
        math.radians(p.imu_roll_deg))
    ry = np.array([[cp, 0.0, sp], [0.0, 1.0, 0.0], [-sp, 0.0, cp]])
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cr, -sr], [0.0, sr, cr]])
    return rx @ ry


def synth_accel(long_accel: float, lat_accel: float,
                p: SimParams,
                road_accel_g: tuple[float, float, float] | None = None,
                road_attitude_rad: tuple[float, float] | None = None,
                slope_rad: float = 0.0,
                bank_rad: float = 0.0
                ) -> tuple[float, float, float]:
    """Акселерометр (g): гравитация (по ориентации IMU) + ускорение движения.

    slope_rad — продольный уклон (LOS-367), >0 — подъём. Машина едет
    параллельно склону: specific force = тяга/сопротивление вдоль X корпуса
    (long_accel) + реакция опоры g·cos(уклон) вдоль Z. Составляющая тяжести
    вдоль склона уже учтена в физике скорости (VehicleModel), поэтому в
    измерение не входит: на подъёме с постоянной скоростью ax = sin(уклон)
    появляется через long_accel, которым мотор держит скорость.

    bank_rad — поперечный уклон (LOS-386), >0 — правый борт ниже. Боковая
    реакция шин на тяжесть склона уже входит в lat_accel (VehicleModel), здесь
    остаётся только нормальная реакция g·cos(уклон)·cos(крен).
    """
    g = p.gravity_ms2
    # В СК корпуса: покой на ровном → (0,0,1) g; движение добавляет long/lat.
    body = np.array([long_accel / g, lat_accel / g,
                     math.cos(slope_rad) * math.cos(bank_rad)])
    if road_accel_g is not None:
        body += np.asarray(road_accel_g)
    body = _road_rot(road_attitude_rad).T @ body
    meas = _mount_rot(p).T @ body
    return float(meas[0]), float(meas[1]), float(meas[2])


def synth_gyro(yaw_rate_rad: float,
               p: SimParams,
               road_gyro_dps: tuple[float, float, float] | None = None,
               road_attitude_rad: tuple[float, float] | None = None
               ) -> tuple[float, float, float]:
    """Гироскоп (dps): вектор (0,0,r) в СК корпуса, спроецированный по IMU."""
    r_dps = math.degrees(yaw_rate_rad)
    body = _road_rot(road_attitude_rad).T @ np.array([0.0, 0.0, r_dps])
    if road_gyro_dps is not None:
        body += np.asarray(road_gyro_dps)
    meas = _mount_rot(p).T @ body
    return (
        float(meas[0]) + p.gyro_bias_dps * 0.0,
        float(meas[1]),
        float(meas[2]) + p.gyro_bias_dps,
    )


def synth_mag(psi_rad: float, p: SimParams,
              road_attitude_rad: tuple[float, float] | None = None,
              slope_rad: float = 0.0,
              bank_rad: float = 0.0
              ) -> tuple[float, float, float]:
    """Магнитометр (мГс): горизонтальное поле Земли (North) в СК корпуса."""
    f = p.mag_field_mga
    # Поле в мире: North = +X. Поворот корпуса по курсу psi (вокруг Z).
    cz, sz = math.cos(psi_rad), math.sin(psi_rad)
    rz_t = np.array([[cz, sz, 0.0], [-sz, cz, 0.0], [0.0, 0.0, 1.0]])
    world = np.array([f, 0.0, 0.0])
    # Нос вверх на уклон: в конвенции _road_rot это pitch = -slope (там
    # pitch>0 даёт ax=-sin, как при наклоне носом вниз). Крен там же >0 —
    # правый борт ниже, как bank_rad (LOS-386).
    level_body = _road_rot((bank_rad, -slope_rad)).T @ rz_t @ world
    body = _road_rot(road_attitude_rad).T @ level_body
    meas = _mount_rot(p).T @ body
    return float(meas[0]), float(meas[1]), float(meas[2])


def lever_arm_accel(out: StepOutput, p: SimParams) -> tuple[float, float]:
    """Добавка к ускорению (м/с², X и Y корпуса) от IMU вне центра масс.

    a_imu = a_cm + α×r + ω×(ω×r) при ω = (0, 0, r): по X −r²·rx − α·ry, по Y
    −r²·ry + α·rx. Знаки те же, что снимает ImuCalibration::
    CorrectForComOffset в прошивке (LOS-384).
    """
    rx, ry = p.imu_offset_x_m, p.imu_offset_y_m
    if rx == 0.0 and ry == 0.0:
        return 0.0, 0.0
    w2 = out.yaw_rate * out.yaw_rate
    alpha = out.yaw_accel
    return -w2 * rx - alpha * ry, -w2 * ry + alpha * rx


def make_frame(out: StepOutput, psi_rad: float, p: SimParams, dt_ms: int = 2,
               rc_throttle: float | None = None,
               rc_steering: float | None = None,
               with_mag: bool = True,
               wifi_keepalive: bool = False,
               road_noise: RoadNoiseModel | None = None,
               slope_rad: float = 0.0,
               bank_rad: float = 0.0
               ) -> SensorFrame:
    """Собрать SensorFrame из выхода модели (для подачи в sim_host, FW-S2.5).

    wifi_keepalive=True — нулевая WiFi-команда каждый кадр. Нужна авто-режимам
    (start_test и калибровки): они требуют неактивного пульта, но без единого
    источника команд сработал бы failsafe и PWM не выдавался бы вовсе.

    slope_rad — продольный уклон (LOS-367), см. synth_accel; должен совпадать
    с VehicleModel.slope_rad, иначе физика и сенсоры разойдутся.
    Уклон задан в СК корпуса и не зависит от курса: машина всегда едет прямо
    вверх/вниз по склону, поворот не переводит уклон в крен.
    bank_rad — поперечный уклон (LOS-386), так же должен совпадать с
    VehicleModel.bank_rad.
    """
    sample = sample_sensors(out, psi_rad, p, dt_ms, road_noise, slope_rad, bank_rad,
                            with_mag=with_mag)
    return control_frame(sample, dt_ms, rc_throttle, rc_steering, with_mag, wifi_keepalive)


def imu_accel(out: StepOutput, p: SimParams) -> tuple[float, float]:
    """Specific force в точке установки IMU [м/с²] до поворота и шума."""
    lx, ly = lever_arm_accel(out, p)
    return out.long_accel + lx, out.lat_accel + ly


def suspension_imu(out, p, slope_rad, bank_rad):
    """Instantaneous specific force [g] and gyro [deg/s] in sensor axes.

    R = Rx(roll) Ry(pitch). Express the moving pitch axis and the road
    normal in the same road frame before differentiating or taking crosses.
    """
    vertical = out.vertical
    _, roll, pitch = vertical.motion.q[:3]
    _, dr, dp = vertical.motion.v[:3]
    az, ddr, ddp = vertical.acceleration[:3]
    c, s = math.cos(roll), math.sin(roll)
    rot = _road_rot((roll, pitch))
    # World orientation Rz(psi) Rx(bank) Ry(-grade) Rx(roll) Ry(pitch).
    # Compose successive angular velocities in the common road frame.
    plane = _road_rot((bank_rad, -slope_rad))
    yaw_axis = plane.T[:, 2]
    bank_axis = plane.T[:, 0]
    pitch_axis = np.array([0.0, 1.0, 0.0])
    db, ds = vertical.plane_rates
    ddb, dds = vertical.plane_accel
    omega = yaw_axis * out.yaw_rate
    alpha = yaw_axis * out.yaw_accel
    if db or ds or ddb or dds:
        alpha += bank_axis * ddb + np.cross(omega, bank_axis * db)
        omega += bank_axis * db
        alpha += pitch_axis * dds + np.cross(omega, pitch_axis * ds)
        omega += pitch_axis * ds
    relative = np.array([dr, c * dp, s * dp])
    alpha += np.array([ddr, c * ddp - s * dr * dp, s * ddp + c * dr * dp]) + np.cross(
        omega, relative
    )
    omega += relative
    arm = rot @ [p.imu_offset_x_m, p.imu_offset_y_m, p.imu_offset_z_m]
    normal = p.gravity_ms2 * math.cos(slope_rad) * math.cos(bank_rad)
    force = np.array([out.long_accel, out.lat_accel, normal + az])
    force += np.cross(alpha, arm) + np.cross(omega, np.cross(omega, arm))
    sensor = _mount_rot(p).T @ rot.T
    return sensor @ force / p.gravity_ms2, np.degrees(sensor @ omega)


def suspended_accel(out, p, slope_rad, bank_rad):
    if not out.substeps:
        return suspension_imu(out, p, slope_rad, bank_rad)[0]
    return sum(
        t * suspension_imu(o, p, slope_rad, bank_rad)[0] for t, o in out.substeps
    ) / sum(t for t, _ in out.substeps)


def sample_sensors(out: StepOutput, psi_rad: float, p: SimParams,
                   dt_ms: float, road_noise: RoadNoiseModel | None,
                   slope_rad: float, bank_rad: float, *,
                   with_mag: bool = True,
                   accel: tuple[float, ...] | None = None) -> SensorFrame:
    """Снять показания. dt_ms здесь — интервал измерений для модели шума."""
    if p.suspension and getattr(out, "vertical", None) is not None:
        # Gyro and attitude at the last accepted sample. Integrate specific
        # force over the exposure including any changes of contact state.
        last = out.substeps[-1][1] if out.substeps else out
        force, gyro = suspension_imu(last, p, slope_rad, bank_rad)
        if accel is not None:
            force = np.asarray(accel)
        elif out.substeps:
            force = suspended_accel(out, p, slope_rad, bank_rad)
        if road_noise:
            force = force + road_noise.accel_noise()
        f = SensorFrame(ax=float(force[0]), ay=float(force[1]), az=float(force[2]),
                        gx=float(gyro[0]), gy=float(gyro[1]), gz=float(gyro[2])+p.gyro_bias_dps)
        if with_mag:
            f.mag_present = True
            f.mx, f.my, f.mz = synth_mag(psi_rad, p, last.vertical.motion.q[1:3],
                                         slope_rad, bank_rad)
        return f
    excitation = road_noise.sample(out.speed, dt_ms) if road_noise and not p.suspension else None
    road_attitude = excitation.attitude_rad if excitation else None
    if accel is None:
        accel = imu_accel(out, p)
    ax, ay, az = synth_accel(
        *accel, p,
        excitation.accel_g if excitation else None,
        road_attitude, slope_rad, bank_rad)
    # Yaw rate — вокруг нормали к склону, т.е. уже ось Z корпуса: уклон
    # гироскоп не поворачивает.
    gx, gy, gz = synth_gyro(
        out.yaw_rate, p, excitation.gyro_dps if excitation else None,
        road_attitude)
    f = SensorFrame(ax=ax, ay=ay, az=az, gx=gx, gy=gy, gz=gz)
    if with_mag:
        f.mag_present = True
        f.mx, f.my, f.mz = synth_mag(psi_rad, p, road_attitude, slope_rad,
                                     bank_rad)
    return f


def control_frame(sample: SensorFrame, dt_ms: int, rc_throttle: float | None,
                  rc_steering: float | None, with_mag: bool, wifi_keepalive: bool) -> SensorFrame:
    """Добавить текущие команды, сохранив отсчёт для повторного чтения."""
    f = replace(sample, dt_ms=dt_ms)
    if not with_mag:
        f.mag_present = False
        f.mx = f.my = f.mz = 0.0
    if rc_throttle is not None or rc_steering is not None:
        f.rc_present = True
        f.rc_throttle = rc_throttle or 0.0
        f.rc_steering = rc_steering or 0.0
    if wifi_keepalive:
        f.wifi_present = True
        f.wifi_throttle = 0.0
        f.wifi_steering = 0.0
    return f
