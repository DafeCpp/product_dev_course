"""Параметры физ-модели машинки (SimParams).

Значения по умолчанию — порядки величин для небольшой RC-машины; точная подгонка
под реальные логи — в FW-S2.6 (validation/fitting).
"""

import math
from dataclasses import dataclass

SHAFT_FIELDS = frozenset(
    [
        "motor_pole_pairs",
        "rear_drive_teeth",
        "rear_ring_teeth",
        "lock_front",
        "lock_rear",
        "inertia_scale_fl",
        "inertia_scale_fr",
        "inertia_scale_rl",
        "inertia_scale_rr",
        "shaft_4wd",
        "pinion_teeth",
        "spur_teeth",
        "drive_teeth",
        "ring_teeth",
        "rotor_inertia",
        "shaft_inertia",
        "carrier_inertia",
        "shaft_damping",
        "diff_damping_front",
        "diff_damping_rear",
        "longitudinal_ns_m",
        "front_radius_scale",
    ]
)

SUSPENSION_FIELDS = frozenset(
    [
        "suspension",
        "Ixx_s",
        "Iyy_s",
        "imu_offset_z_m",
        "unsprung_mass_front",
        "ks_front",
        "cs_front",
        "kt_front",
        "ct_front",
        "bump_front",
        "droop_front",
        "unsprung_mass_rear",
        "ks_rear",
        "cs_rear",
        "kt_rear",
        "ct_rear",
        "bump_rear",
        "droop_rear",
    ]
)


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

    # LOS-590. Numeric flags preserve the schema-1 profile format.
    four_wheel: float = 0.0
    front_track_m: float = 0.0
    rear_track_m: float = 0.0
    wheel_inertia_kg_m2: float = 0.0  # one wheel, not the equivalent group
    ackermann: float = 1.0
    lateral_load_transfer: float = 0.0  # numeric switch for schema 1
    lateral_moment_front_share: float = 0.5  # roll moment, independent of drive

    # LOS-592: SI, per wheel. Zero values in legacy profiles mean unspecified.
    suspension: float = 0.0
    Ixx_s: float = 0.0
    Iyy_s: float = 0.0
    imu_offset_z_m: float = 0.0
    unsprung_mass_front: float = 0.0
    ks_front: float = 0.0
    cs_front: float = 0.0
    kt_front: float = 0.0
    ct_front: float = 0.0
    bump_front: float = 0.0
    droop_front: float = 0.0
    unsprung_mass_rear: float = 0.0
    ks_rear: float = 0.0
    cs_rear: float = 0.0
    kt_rear: float = 0.0
    ct_rear: float = 0.0
    bump_rear: float = 0.0
    droop_rear: float = 0.0

    # LOS-593. SI, inertias at their named shafts, one final pair per axle.
    # LOS-595. An omitted rear pair (0, 0) follows the front.
    motor_pole_pairs: float = 2.0
    rear_drive_teeth: float = 0.0
    rear_ring_teeth: float = 0.0
    lock_front: float = 0.0
    lock_rear: float = 0.0
    inertia_scale_fl: float = 1.0
    inertia_scale_fr: float = 1.0
    inertia_scale_rl: float = 1.0
    inertia_scale_rr: float = 1.0
    shaft_4wd: float = 0.0
    pinion_teeth: float = 0.0
    spur_teeth: float = 0.0
    drive_teeth: float = 0.0
    ring_teeth: float = 0.0
    rotor_inertia: float = 0.0
    shaft_inertia: float = 0.0
    carrier_inertia: float = 0.0
    shaft_damping: float = 0.0
    diff_damping_front: float = 0.0
    diff_damping_rear: float = 0.0
    longitudinal_ns_m: float = 0.0
    front_radius_scale: float = 1.0

    def __post_init__(self) -> None:
        self.validate_geometry()

    def validate_height(self) -> None:
        h = self.com_height_m
        if (isinstance(h, bool) or not isinstance(h, (int, float))
                or not math.isfinite(h) or h < 0):
            raise ValueError("com_height_m должна быть конечной и неотрицательной")

    def validate_geometry(self) -> None:
        self.validate_height()
        for key in SHAFT_FIELDS:
            v = getattr(self, key)
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0:
                raise ValueError(f"Invalid driveline parameter {key}")
            if key in ("rear_drive_teeth", "rear_ring_teeth") and not v:
                continue
            if key.endswith("_teeth") and (v != int(v) or (self.shaft_4wd and v < 1)):
                raise ValueError(f"Expected positive integer {key}")
        if bool(self.rear_drive_teeth) != bool(self.rear_ring_teeth):
            raise ValueError("Specify a complete rear gear pair")
        if self.motor_pole_pairs < 1 or self.motor_pole_pairs != int(self.motor_pole_pairs):
            raise ValueError("Expected integer motor pole pairs")
        if any(k not in (0, 1) for k in (self.lock_front, self.lock_rear)):
            raise ValueError("Invalid differential lock")
        scales = (self.inertia_scale_fl, self.inertia_scale_fr,
                  self.inertia_scale_rl, self.inertia_scale_rr)
        if min(scales) <= 0:
            raise ValueError("Expected positive inertia scales")
        if not self.shaft_4wd and (
            self.lock_front or self.lock_rear or any(x != 1 for x in scales)
        ):
            raise ValueError("Locks and asymmetric inertias require rigid shaft")
        if self.shaft_4wd not in (0, 1) or self.front_radius_scale <= 0:
            raise ValueError("Invalid shaft switch or radius")
        if self.shaft_4wd and not self.longitudinal_ns_m:
            raise ValueError(
                "Rigid shaft requires finite positive longitudinal contact slope"
            )
        if self.longitudinal_ns_m and (not self.four_wheel or self.drag_coeff):
            raise ValueError("Compliant contacts require four_wheel and drag_coeff=0")
        if self.front_radius_scale != 1 and not self.longitudinal_ns_m:
            raise ValueError("Radius experiment requires compliant contacts")
        for key in SUSPENSION_FIELDS:
            value = getattr(self, key)
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"Invalid parameter {key}")
        if self.suspension not in (0, 1):
            raise ValueError("Invalid suspension switch or IMU height")
        if self.suspension:
            if not self.four_wheel or self.lateral_load_transfer:
                raise ValueError(
                    "Suspension requires four_wheel with static transfer off"
                )
            for key in SUSPENSION_FIELDS - {"imu_offset_z_m"}:
                value = getattr(self, key)
                if value < 0 or (value == 0 and not key.startswith(("cs_", "ct_"))):
                    raise ValueError(f"Invalid suspension parameter {key}")
            if (
                not self.wheelbase_L > 0
                or self.unsprung_mass_front
                >= self.mass * self.com_b / (2 * self.wheelbase_L)
                or self.unsprung_mass_rear
                >= self.mass * self.com_a / (2 * self.wheelbase_L)
            ):
                raise ValueError(
                    "Suspension requires positive sprung load on each axle"
                )
        if self.four_wheel not in (0, 1) or self.ackermann not in (0, 1):
            raise ValueError("four_wheel and ackermann must be 0 or 1")
        if self.lateral_load_transfer not in (0, 1) or (
            self.lateral_load_transfer and not self.four_wheel
        ):
            raise ValueError("lateral_load_transfer must be 0 or 1 and requires four_wheel")
        if not 0 <= self.lateral_moment_front_share <= 1:
            raise ValueError("lateral_moment_front_share must lie in [0, 1]")
        if self.four_wheel:
            positive = (self.front_track_m, self.rear_track_m, self.wheel_radius_m,
                        self.wheel_inertia_kg_m2, self.mass, self.Iz, self.com_a,
                        self.com_b, self.gravity_ms2, self.motor_tau)
            if not all(0 < x < math.inf for x in positive):
                raise ValueError("four_wheel requires finite positive geometry and inertia")
            if self.wheel_inertia_eq_kg_m2 != 0:
                raise ValueError("four_wheel uses wheel_inertia_kg_m2 only")
            if not math.isclose(self.wheelbase_L, self.com_a + self.com_b):
                raise ValueError("wheelbase_L must equal com_a + com_b")
            if not (0 <= self.drive_front_share <= 1 and math.isfinite(self.tire_mu)
                    and all(0 <= x < math.inf for x in (self.drag_coeff, self.Caf,
                                                        self.Car, self.servo_slew_dps))):
                raise ValueError("Invalid four_wheel drive or tire parameters")
            if not 0 <= self.servo_max_deg < 90 or (self.ackermann and
                    self.front_track_m * math.tan(math.radians(self.servo_max_deg))
                    >= 2 * self.wheelbase_L):
                raise ValueError("Degenerate steering geometry")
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
