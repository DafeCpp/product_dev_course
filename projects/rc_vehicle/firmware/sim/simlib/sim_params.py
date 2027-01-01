"""Параметры физ-модели машинки (SimParams).

Значения по умолчанию — порядки величин для небольшой RC-машины; точная подгонка
под реальные логи — в FW-S2.6 (validation/fitting).
"""

import math
from dataclasses import dataclass


@dataclass
class SimParams:
    # ── Геометрия / масса ────────────────────────────────────────────────────
    mass: float = 3.0  # кг
    wheelbase_L: float = 0.30  # м (база)
    com_a: float = 0.15  # м, передняя ось → ЦМ
    com_b: float = 0.15  # м, ЦМ → задняя ось
    Iz: float = 0.05  # кг·м² (момент инерции по рысканью)

    # ── Шины (динамическая модель) ───────────────────────────────────────────
    Caf: float = 60.0  # Н/рад, жёсткость увода передней оси
    Car: float = 60.0  # Н/рад, задней

    # ── Сцепление (LOS-370) ──────────────────────────────────────────────────
    # tire_mu > 0 включает предел сцепления: продольная сила привода не больше
    # μ·N (лишняя тяга уходит в пробуксовку колёс), а боковая сила оси
    # насыщается по эллипсу трения sqrt((μ·N)² − Fx²). 0 — линейные шины без
    # предела, как раньше.
    tire_mu: float = 0.0
    # Доля тяги на переднюю ось (Himoto SCT-16 — 4WD).
    drive_front_share: float = 0.5

    # ── Мотор ────────────────────────────────────────────────────────────────
    max_accel: float = 8.0  # м/с² при throttle=1 (после мёртвой зоны)
    motor_tau: float = 0.15  # с, постоянная времени throttle→ускорение
    motor_deadzone: float = 0.05  # breakaway: |throttle| ниже → тяги нет
    # 1/с, линейное сопротивление по продольной скорости. При tire_mu > 0
    # считается противо-ЭДС мотора: тормозит колёса, а не корпус, поэтому
    # во время пробуксовки корпус им не тормозится.
    drag_coeff: float = 0.8

    # ── Серво руля ───────────────────────────────────────────────────────────
    servo_max_deg: float = 25.0  # макс. угол руля при steering=±1
    servo_slew_dps: float = 600.0  # град/с, скорость отработки серво

    # ── Ориентация IMU относительно корпуса (град) ───────────────────────────
    imu_pitch_deg: float = 0.0
    imu_roll_deg: float = 0.0
    # Положение IMU относительно центра масс в СК корпуса [м], X вперёд, Y
    # влево (LOS-384). Вне центра масс акселерометр видит ещё ω×(ω×r) и α×r:
    # их находит калибровка CoM offset (пункт 7.6 протокола).
    imu_offset_x_m: float = 0.0
    imu_offset_y_m: float = 0.0

    # ── Сенсоры / среда ──────────────────────────────────────────────────────
    gravity_ms2: float = 9.80665  # м/с²
    mag_field_mga: float = 500.0  # мГс, горизонтальная компонента поля Земли
    gyro_bias_dps: float = 0.0  # смещение гироскопа (опц.)

    # ── Дорожное возбуждение IMU (LOS-287) ─────────────────────────────────
    # sigma(v) = sigma_0 + sigma_per_ms * abs(v). Акселерометр на логах почти
    # декоррелирован уже через один тик телеметрии, поэтому его шум — белый.
    road_ax_sigma_0_g: float = 0.03
    road_ax_sigma_per_ms: float = 0.09
    road_ay_sigma_0_g: float = 0.045
    road_ay_sigma_per_ms: float = 0.19
    road_az_sigma_0_g: float = 0.05
    road_az_sigma_per_ms: float = 0.18

    # gx/gy в дорожных логах имеют короткую колебательную автокорреляцию.
    # Амплитуда также растёт со скоростью, частота/damping задают AR(2)-спектр.
    road_roll_rate_sigma_0_dps: float = 8.0
    road_roll_rate_sigma_per_ms: float = 15.0
    road_pitch_rate_sigma_0_dps: float = 6.0
    road_pitch_rate_sigma_per_ms: float = 12.0
    road_roll_frequency_hz: float = 10.7
    road_pitch_frequency_hz: float = 6.7
    road_attitude_damping: float = 0.28

    # Высота ЦМ над дорогой [м]. Ноль выключает перенос нагрузки (LOS-581).
    com_height_m: float = 0.0

    # Радиус качения [м] и суммарная инерция на колёсах [кг·м²].
    # Нулевая инерция сохраняет прежнюю модель пробуксовки.
    wheel_radius_m: float = 0.0
    wheel_inertia_eq_kg_m2: float = 0.0

    # Форма боковой силы (LOS-582), 0 сохраняет жёсткое насыщение.
    tire_shape_c: float = 0.0

    def __post_init__(self) -> None:
        self.validate_geometry()

    def validate_height(self) -> None:
        h = self.com_height_m
        if (isinstance(h, bool) or not isinstance(h, (int, float))
                or not math.isfinite(h) or h < 0):
            raise ValueError("com_height_m должна быть конечной и неотрицательной")

    def validate_geometry(self) -> None:
        self.validate_height()
        c = self.tire_shape_c
        if type(c) not in (int, float) or not (c == 0 or 1 < c < 2):
            raise ValueError("tire_shape_c должна быть равна 0 или лежать строго между 1 и 2")
        for name in ("wheel_radius_m", "wheel_inertia_eq_kg_m2"):
            value = getattr(self, name)
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or value < 0):
                raise ValueError(f"{name}: требуется конечное неотрицательное число")
        if self.wheel_inertia_eq_kg_m2 > 0:
            if not self.wheel_radius_m:
                raise ValueError("При ненулевой инерции нужен wheel_radius_m > 0")
            mass_eq = self.wheel_inertia_eq_kg_m2 / self.wheel_radius_m / self.wheel_radius_m
            if not 0 < mass_eq < math.inf:
                raise ValueError("Приведённая масса J/R² вне численного диапазона")
            if not 0 < self.mass < math.inf or not 0 <= self.drag_coeff < math.inf:
                raise ValueError("Вращение колёс требует mass > 0 и drag_coeff ≥ 0")


def fitted_params_2026_07_18() -> SimParams:
    """SimParams, подогнанные под реальные заезды 2026-07-18 (FW-S2.6).

    Тонкая обёртка над реестром профилей (FW-S2.9): числа лежат в
    `simlib/data/profiles/fitted_2026_07_18.json`, отчёт —
    `reports/validation-2026-07-18.md`.
    """
    # Импорт локальный: profiles импортирует sim_params, модульный импорт здесь
    # даст цикл и уронит `import simlib`. Не поднимать наверх файла.
    from .profiles import get_profile

    return get_profile("fitted_2026_07_18")


def fitted_dynamic_params_2026_07_18() -> SimParams:
    """Dynamic SimParams, подогнанные по yaw реальных заездов 2026-07-18.

    Продольная динамика и серво унаследованы от `fitted_2026_07_18`, а
    `Caf`/`Car`/`Iz` идентифицированы LOS-223 по snake и двум кругам.
    """
    from .profiles import get_profile

    return get_profile("fitted_dynamic_2026_07_18")
