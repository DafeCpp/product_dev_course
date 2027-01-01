"""Closed-loop SIL: Python-модель ↔ sim_host (FW-S2.5).

Замыкает контур через interactive-режим sim_host (FW-S2.1):
  сценарий задаёт RC-команду → sim_host (реальная прошивка) считает applied PWM
  → физ-модель (FW-S2.4) интегрирует шаг → синтезирует сырые сенсоры → обратно.
По умолчанию физика работает на 2000 Гц, прошивка — на 500 Гц.
Полный тракт прошивки в контуре (калибровка/Madgwick/EKF).
"""

import math
import subprocess

from .imu_timing import ImuSampler, ImuTiming
from .profiles import get_profile
from .sensors import RoadNoiseModel, control_frame, make_frame
from .sim_host_runner import OversteerReplayConfig
from .sim_params import SimParams
from .vesc_config import VescConfig
from .vehicle_model import StepOutput, VehicleModel


# Closed-loop SIL моделирует конкретную машинку, поэтому его штатный профиль —
# последний полностью измеренный. SimParams()/VehicleModel() остаются generic
# baseline для unit-тестов и синтетических экспериментов.
DEFAULT_CLOSED_LOOP_PROFILE = "fitted_2026_08_02"

# Калибровка IMU в покое при каждом старте (CalibrationManager::
# StartAutoCalibration, Full, 1000 семплов). Пока она идёт, прошивка держит газ
# в нейтрали (LOS-380); на тике, где сбор закончился, газ уже проходит.
BOOT_CALIB_TICKS = 1000


class ClosedLoopSim:
    def __init__(self, sim_host_bin: str, params: SimParams | None = None,
                 dynamic: bool = False, identity_calib: bool = False,
                 drive_mode: str | None = None,
                 speed_limit: float | None = None,
                 stabilize: bool = False,
                 start_test: str | None = None,
                 target_accel: float | None = None,
                 test_duration: float | None = None,
                 test_steering: float | None = None,
                 wifi_keepalive: bool = False,
                 sensor_noise: bool = True,
                 noise_seed: int = 0,
                 oversteer: OversteerReplayConfig | None = None,
                 kids_accel_limit: bool = True,
                 kids_anti_spin: bool = True,
                 pitch_comp: bool = False,
                 slip_target_deg: float | None = None,
                 kids_preset: str | None = None,
                 slope_deg: float = 0.0,
                 bank_deg: float = 0.0,
                 roll_comp_gain: float | None = None,
                 madgwick_beta: float | None = None,
                 lpf_cutoff_hz: float | None = None,
                 com_offset: tuple[float, float] | None = None,
                 start_com_calib_at_ms: int | None = None,
                 *, physics_dt_us: int | None = 500, vesc: VescConfig | None = None,
                 imu_timing: ImuTiming | None = None):
        if vesc and vesc.source != "vesc_pwm":
            raise ValueError("ClosedLoopSim требует vesc_pwm")
        if physics_dt_us is not None and (
                type(physics_dt_us) is not int or physics_dt_us <= 0):
            raise ValueError("physics_dt_us должен быть целым числом > 0")
        if imu_timing is not None and physics_dt_us and imu_timing.period_us < physics_dt_us:
            raise ValueError("period_us не может быть меньше шага физики")
        self._physics_dt_us = physics_dt_us
        self.p = (params if params is not None
                  else get_profile(DEFAULT_CLOSED_LOOP_PROFILE))
        self.model = VehicleModel(self.p, dynamic=dynamic, slope_deg=slope_deg,
                                  bank_deg=bank_deg, vesc=vesc)
        # StepOutput предыдущего тика → сенсоры текущего кадра (на старте — покой).
        self.last_out = StepOutput(0.0, 0.0, 0.0, 0.0, 0.0)
        self.road_noise = RoadNoiseModel(self.p, noise_seed) if sensor_noise else None

        self.imu = (ImuSampler(imu_timing, self.model, self.road_noise)
                    if imu_timing is not None else None)

        args = [sim_host_bin, "--interactive"]
        if identity_calib:
            args.append("--identity-calib")
        if drive_mode:
            args += ["--drive-mode", drive_mode]
        if speed_limit is not None:
            args += ["--speed-limit", repr(float(speed_limit))]
        if stabilize:
            args.append("--stabilize")
        if not kids_accel_limit:
            args.append("--no-kids-accel-limit")
        if not kids_anti_spin:
            args.append("--no-kids-anti-spin")
        if pitch_comp:
            args.append("--pitch-comp")
        if roll_comp_gain is not None:
            args += ["--roll-comp", repr(float(roll_comp_gain))]
        if slip_target_deg is not None:
            args += ["--slip-target-deg", repr(float(slip_target_deg))]
        if kids_preset:
            args += ["--kids-preset", kids_preset]
        if madgwick_beta is not None:
            args += ["--madgwick-beta", repr(float(madgwick_beta))]
        if lpf_cutoff_hz is not None:
            args += ["--lpf-cutoff-hz", repr(float(lpf_cutoff_hz))]
        if com_offset is not None:
            args += ["--com-offset", *(repr(float(v)) for v in com_offset)]
        if oversteer is not None:
            args += ["--oversteer",
                     "--oversteer-slip-thresh", repr(float(oversteer.slip_thresh_deg)),
                     "--oversteer-rate-thresh", repr(float(oversteer.rate_thresh_deg_s)),
                     "--oversteer-throttle-reduction",
                     repr(float(oversteer.throttle_reduction))]
        if start_test:
            args += ["--start-test", start_test]
        if start_com_calib_at_ms is not None:
            args += ["--start-com-calib", str(int(start_com_calib_at_ms))]
        if start_test or start_com_calib_at_ms is not None:
            if target_accel is not None:
                args += ["--target-accel", repr(float(target_accel))]
            if test_duration is not None:
                args += ["--test-duration", repr(float(test_duration))]
            if test_steering is not None:
                args += ["--test-steering", repr(float(test_steering))]
        # Авто-манёвр ведёт машину сам, RC-команд нет → без keepalive сработал
        # бы failsafe и PWM не выдавался бы.
        self.wifi_keepalive = (wifi_keepalive or start_test is not None
                               or start_com_calib_at_ms is not None)
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
        header = self.proc.stdout.readline()
        if not header:
            raise RuntimeError("sim_host: нет заголовка на старте")
        self.header = header.strip().split(",")

    def step(self, dt_ms: int = 2, rc_throttle: float | None = None,
             rc_steering: float | None = None, with_mag: bool = True) -> dict:
        """Один тик контура. rc_*=None → команды нет (failsafe-сценарий).

        Возвращает выход прошивки (dict по колонкам sim_host).
        """
        # Проверяем до изменения состояния датчиков и отправки кадра в sim_host.
        if type(dt_ms) is not int or not 0 < dt_ms <= 0xFFFFFFFF:
            raise ValueError("dt_ms должен быть положительным uint32")
        tick_us = dt_ms * 1000
        step_us = self._physics_dt_us if self._physics_dt_us is not None else tick_us
        physics_substeps, remainder = divmod(tick_us, step_us)
        if remainder:
            raise ValueError("Период управления должен быть кратен physics_dt_us")

        if self.imu is not None:
            if self.imu.timing.period_us < step_us:
                raise ValueError("period_us не может быть меньше шага физики")
            frame = control_frame(self.imu.read(self.last_out), dt_ms, rc_throttle,
                                  rc_steering, with_mag, self.wifi_keepalive)
        else:
            frame = make_frame(self.last_out, self.model.state.psi, self.p,
                               dt_ms=dt_ms, rc_throttle=rc_throttle,
                               rc_steering=rc_steering, with_mag=with_mag,
                               wifi_keepalive=self.wifi_keepalive,
                               road_noise=self.road_noise,
                               slope_rad=self.model.slope_rad,
                               bank_rad=self.model.bank_rad)
        self.proc.stdin.write(frame.to_csv() + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("sim_host закрылся неожиданно")
        row = {h: float(v) for h, v in zip(self.header, line.strip().split(","))}
        # Модель интегрирует ПРИМЕНЁННЫЙ выход прошивки → состояние следующего тика.
        dt = step_us / 1_000_000
        for _ in range(physics_substeps):
            self.last_out = self.model.step(dt, row["throttle"], row["steering"])
            if self.imu is not None:
                self.imu.advance(step_us, self.last_out)
        return row

    def set_slope(self, slope_deg: float) -> None:
        """Сменить продольный уклон на ходу (LOS-367): калибровка IMU на старте
        принимает текущую гравитацию за горизонт, поэтому склон для сценариев
        задают уже после неё."""
        self.model.slope_rad = math.radians(slope_deg)

    def set_bank(self, bank_deg: float) -> None:
        """Сменить поперечный уклон на ходу (LOS-386), >0 — правый борт ниже.
        Как и склон, включают после калибровки IMU."""
        self.model.bank_rad = math.radians(bank_deg)

    def wait_boot_calibration(self) -> list[dict]:
        """Простоять в нейтрали калибровку IMU при старте, как водитель,
        который включил машину и ждёт: до её конца газ не проходит."""
        return self.run(BOOT_CALIB_TICKS, rc_throttle=0.0, rc_steering=0.0)

    def run(self, n: int, dt_ms: int = 2, rc_throttle=None, rc_steering=None,
            with_mag: bool = True) -> list[dict]:
        """Прогнать n тиков с постоянной командой (или callable(i)->(thr,str))."""
        rows = []
        for i in range(n):
            if callable(rc_throttle) or callable(rc_steering):
                thr = rc_throttle(i) if callable(rc_throttle) else rc_throttle
                steer = rc_steering(i) if callable(rc_steering) else rc_steering
            else:
                thr, steer = rc_throttle, rc_steering
            rows.append(self.step(dt_ms, thr, steer, with_mag))
        return rows

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
