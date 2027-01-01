"""Модель динамики RC-машины (кинематический + динамический велосипед).

Состояние интегрируется по шагу dt; на выходе — продольное/боковое ускорение,
yaw rate и скорость (вход для синтеза сенсоров, см. sensors.py).
"""

import copy
import itertools
import math
from dataclasses import dataclass, replace

from . import driveline as shaft
from . import four_wheel, lateral
from .load_transfer import LoadTransfer
from .sim_params import SimParams
from .suspension import Motion, Response, Road, Suspension, VerticalError
from .battery import Battery
from .vesc import VescDrive
from .vesc_config import VescConfig
from .wheel_contact import solve_contact

# Границы чистых веток. Между ними плавно включаем боковую динамику.
_KINEMATIC_MAX_SPEED = 0.2  # м/с
_DYNAMIC_MIN_SPEED = 0.5  # м/с
_RELAX_TAU = 0.01  # с, время релаксации в середине полосы

# Во сколько раз быстрее корпуса раскручиваются сорвавшиеся колёса при той же
# лишней тяге: инерция колёс и трансмиссии мала относительно массы машины
# (LOS-370). Точное значение влияет только на величину slip ratio.
_WHEEL_SPIN_GAIN = 5.0


@dataclass
class VehicleState:
    x: float = 0.0  # м
    y: float = 0.0  # м
    psi: float = 0.0  # рад, курс
    v: float = 0.0  # м/с, продольная скорость
    vy: float = 0.0  # м/с, боковая (динамика)
    r: float = 0.0  # рад/с, yaw rate
    accel: float = 0.0  # м/с², текущее продольное ускорение после лага мотора
    servo_deg: float = 0.0  # текущий угол серво
    wheel_v: float = 0.0  # м/с, окружная скорость ведущих колёс (LOS-370)
    omega: tuple[float, ...] = (0., 0., 0., 0.)  # рад/с FL FR RL RR


@dataclass
class StepOutput:
    long_accel: float  # м/с², продольное ускорение корпуса (specific force x)
    lat_accel: float  # м/с², боковое ускорение корпуса (specific force y)
    yaw_rate: float  # рад/с
    speed: float  # м/с
    delta_rad: float  # текущий угол руля
    wheel_speed: float = 0.0  # м/с, окружная скорость колёс (LOS-370)
    # (wheel_v − v) / max(|wheel_v|, |v|): >0 — колёса обгоняют корпус вперёд
    # (пробуксовка при разгоне), <0 — отстают (юз при торможении или
    # пробуксовка назад на реверсе). 0 — катятся без проскальзывания.
    slip_ratio: float = 0.0
    yaw_accel: float = 0.0  # рад/с², для акселерометра вне центра масс (LOS-384)


@dataclass
class FourWheelOutput(StepOutput):
    contacts: tuple[four_wheel.Contact, ...] = ()
    max_abs_slip: float = 0.0
    worst_wheel: str | None = None
    residual: float = 0.0
    evaluations: int = 0
    transfer: LoadTransfer | None = None
    vertical: Response | None = None
    driveline: shaft.Balance | None = None
    # Only populated on subdivision. Contacts/transfer describe the last leaf.
    substeps: tuple[tuple[float, "FourWheelOutput"], ...] = ()


class VehicleModel:
    def __init__(self, params: SimParams | None = None, dynamic: bool = False,
                 slope_deg: float = 0.0, bank_deg: float = 0.0,
                 *, vesc: VescConfig | None = None, road: Road | None = None,
                 battery: Battery | None = None):
        """slope_deg: продольный уклон (LOS-367), >0 — подъём в гору.

        Здесь — только физика скорости (тяжесть вдоль склона); реакцию опоры
        для IMU синтезирует sensors.make_frame(slope_rad=...). Уклон можно
        менять на ходу через slope_rad.

        bank_deg: поперечный уклон (LOS-386), >0 — правый борт ниже (как
        roll > 0 в прошивке). Тяжесть g·sin(крен) тянет корпус вправо (−Y),
        шины держат её боковой силой, и lat_accel (сумма сил шин / масса)
        включает эту реакцию, как её меряет акселерометр. Уклон, как и
        продольный, задан в СК корпуса и от курса не зависит.
        """
        if battery and not vesc:
            raise ValueError("Dynamic battery requires VESC")
        self.p = params or SimParams()
        self.p.validate_geometry()
        if self.p.four_wheel and not dynamic:
            raise ValueError("four_wheel requires dynamic=True")
        self.local_mu: tuple[float, ...] | None = None
        if vesc and not self.p.four_wheel and self.p.wheel_inertia_eq_kg_m2 <= 0:
            raise ValueError("VESC требует wheel_radius_m и wheel_inertia_eq_kg_m2 > 0")
        self._bench_nm: float | None = None
        self.bench_normals: tuple[float, ...] | None = None
        if vesc and self.p.longitudinal_ns_m:
            if vesc.damping_ns_m or vesc.efficiency != 1:
                raise ValueError(
                    "Use ideal VESC gearing with mechanical losses in driveline"
                )
            if self.p.shaft_4wd and (
                vesc.pole_pairs != self.p.motor_pole_pairs
                or not math.isclose(
                    vesc.gear_ratio,
                    shaft.Gears.from_params(self.p).ratio,
                    rel_tol=1e-12,
                )
            ):
                raise ValueError(
                    "VESC ratio or pole pairs conflict with shaft profile"
                )
        self.vesc = VescDrive(vesc, battery) if vesc else None
        self.lateral_stats: lateral.Diagnostics | None = None
        self.dynamic = dynamic
        self.state = VehicleState()
        self.slope_rad = math.radians(slope_deg)
        self.bank_rad = math.radians(bank_deg)
        self._wheels_spinning = False
        self._spin_dir = 1.0
        self.road = road
        self._reset_suspension()

    def _reset_suspension(self):
        self.suspension = Suspension(self.p, self._gn()) if self.p.suspension else None
        self.motion = Motion()
        self._initial_ay = 0.0
        self._plane = self.bank_rad, -self.slope_rad
        self._plane_rates = (0.0, 0.0)
        if self.suspension and not self.slope_rad:
            # Pure bank, supported at rest by lateral friction.
            fy = -self.p.mass * self._bank_accel()
            if (
                not self.p.tire_mu
                or abs(fy) <= self.p.mass * self._gn() * self.p.tire_mu
            ):
                self.motion = self.suspension.equilibrium(fy=fy)
                self._initial_ay = fy / self.p.mass

    def initial_output(self) -> StepOutput:
        if self.suspension:
            return FourWheelOutput(
                0.0,
                self._initial_ay,
                0.0,
                0.0,
                0.0,
                vertical=self.suspension.initial(self.motion),
            )
        return StepOutput(0.0, 0.0, 0.0, 0.0, 0.0)

    def _gn(self):
        return self.p.gravity_ms2 * math.cos(self.slope_rad) * math.cos(self.bank_rad)

    def _road_at(self, offset):
        if self.road is None:
            return (0.0,) * 4
        s = self.state
        # First-order pose prediction from the accepted state of this substep.
        c, sn = math.cos(s.psi), math.sin(s.psi)
        x = s.x + offset * (c * s.v - sn * s.vy)
        y = s.y + offset * (sn * s.v + c * s.vy)
        c, sn = math.cos(s.psi + offset * s.r), math.sin(s.psi + offset * s.r)
        heights = tuple(
            self.road(
                x + c * a - sn * b, y + sn * a + c * b, self.motion.time + offset, i
            )
            for i, (a, b) in enumerate(zip(self.suspension.x, self.suspension.y))
        )
        if not all(map(math.isfinite, heights)):
            raise ValueError("Non-finite road height")
        return heights

    def reset(self) -> None:
        """Reset actuators, contacts and local road overrides, preserving grade."""
        self.state = VehicleState()
        self.vesc = VescDrive(self.vesc.c, self.vesc.initial_battery) if self.vesc else None
        self.bench_normals = None
        self.local_mu = self.lateral_stats = None
        self._reset_suspension()
        self._wheels_spinning = False
        self._spin_dir = 1.0

    # ── Подмодели актуаторов ─────────────────────────────────────────────────
    def _motor_accel_cmd(self, throttle: float) -> float:
        """Команда газа → целевое ускорение (мёртвая зона/breakaway, FW-R5)."""
        dz = self.p.motor_deadzone
        if abs(throttle) <= dz:
            return 0.0
        sign = 1.0 if throttle > 0.0 else -1.0
        span = max(1e-6, 1.0 - dz)
        return sign * self.p.max_accel * (abs(throttle) - dz) / span

    def _servo_angle(self, steering: float, dt: float) -> float:
        """Серво руля: лимит хода + slew rate (FW-R12)."""
        steering = max(-1.0, min(1.0, steering))
        target = self.p.servo_max_deg * steering
        max_step = self.p.servo_slew_dps * dt
        diff = target - self.state.servo_deg
        if diff > max_step:
            diff = max_step
        elif diff < -max_step:
            diff = -max_step
        self.state.servo_deg += diff
        return math.radians(self.state.servo_deg)

    # ── Шаг интегрирования ───────────────────────────────────────────────────
    def step_torque(self, dt: float, motor_nm: float, steering: float) -> FourWheelOutput:
        """One bench step at signed rotor torque, including any contact retries."""
        if not self.p.shaft_4wd or self.vesc or not math.isfinite(motor_nm):
            raise ValueError("Expected finite rotor torque on a rigid shaft without ESC")
        self._bench_nm = motor_nm
        try:
            return self.step(dt, 0., steering)
        finally:
            self._bench_nm = None

    def _reference_speed(self, patches):
        # The ESC gear ratio refers to the front carrier even for GF != GR.
        if self.p.shaft_4wd:
            return sum(self.state.omega[:2]) / 2
        return four_wheel.weighted(patches, self.state.omega)

    def step(self, dt: float, throttle: float, steering: float) -> StepOutput:
        p = self.p
        s = self.state

        self.lateral_stats = None
        if not math.isfinite(dt) or dt < 0:
            raise ValueError("dt должен быть конечным и неотрицательным")
        if p.four_wheel:
            if len(s.omega) != 4 or not all(map(math.isfinite, s.omega)):
                raise ValueError("Expected four finite angular velocities")
            if p.shaft_4wd:
                shaft.speeds(shaft.Gears.from_params(p), s.omega)
            if self.local_mu is not None and (len(self.local_mu) != 4 or not all(
                    0 <= mu < math.inf for mu in self.local_mu)):
                raise ValueError("local_mu requires four finite nonnegative values")
            if dt == 0:
                delta = math.radians(s.servo_deg)
                patches = four_wheel.geometry(p, delta)
                u = p.wheel_radius_m * self._reference_speed(patches)
                vx = four_wheel.weighted(patches, (i.velocity(s.v, s.vy, s.r)[0]
                                                    for i in patches))
                return FourWheelOutput(0., 0., s.r, s.v, delta, u, four_wheel.slip(u, vx))
        if p.wheel_inertia_eq_kg_m2 and dt == 0:
            return StepOutput(0.0, 0.0, s.r, s.v, math.radians(s.servo_deg),
                              s.wheel_v, self._slip_ratio())

        # long_accel — specific force по X корпуса (тяга минус сопротивление):
        # именно её меряет акселерометр. Тяжесть вдоль склона меняет скорость,
        # но акселерометром не видна (свободное падение по склону).
        grade_accel = p.gravity_ms2 * math.sin(self.slope_rad)
        if p.four_wheel:
            if self.suspension:
                grade_accel *= math.cos(self.bank_rad)
                out = self._suspended_step(dt, throttle, steering, grade_accel)
                # The macro plane is sampled once per external step. Retries
                # and subdivisions must not differentiate it a second time.
                plane = self.bank_rad, -self.slope_rad
                rates = tuple((x - y) / dt for x, y in zip(plane, self._plane))
                accel = tuple((x - y) / dt for x, y in zip(rates, self._plane_rates))
                self._plane, self._plane_rates = plane, rates
                if any(rates) or any(accel):

                    def orient(z):
                        return replace(
                            z,
                            plane_rates=rates,
                            plane_accel=accel,
                            outside=z.outside or max(map(abs, rates)) > 2.0,
                        )

                    out.vertical = orient(out.vertical)
                    for _, leaf in out.substeps:
                        leaf.vertical = orient(leaf.vertical)
                return out
            return self._advance_four(dt, throttle, steering, grade_accel, 0)
        self._motor_lag(dt, throttle)
        if p.wheel_inertia_eq_kg_m2 > 0:
            # Решатель уже обновляет обе скорости одним импульсом.
            low, high = self._traction_limits() if p.tire_mu > 0 else (-math.inf, math.inf)
            if self.vesc is None:
                torque = p.mass * p.wheel_radius_m * s.accel
                damping = p.mass * p.drag_coeff
            else:
                torque = self.vesc.step(dt, throttle, s.wheel_v / p.wheel_radius_m,
                                        p.wheel_inertia_eq_kg_m2)
                damping = self.vesc.c.damping_ns_m
                if self.vesc.c.wheels_up:
                    low = high = 0.0
            s.wheel_v, s.v, force = solve_contact(
                dt=dt, mass=p.mass, radius=p.wheel_radius_m,
                inertia=p.wheel_inertia_eq_kg_m2, u=s.wheel_v, v=s.v,
                q=s.r * s.vy - grade_accel, torque=torque, damping=damping,
                force_min=p.mass * low, force_max=p.mass * high)
            long_accel = force / p.mass
        else:
            long_accel = self._traction_limited_accel(dt, grade_accel)
            # v — продольная скорость в СК корпуса, поэтому у твёрдого тела
            # v̇x = Fx/m + r·vy (у боковой оси симметрично v̇y = Fy/m − r·vx).
            # Без связи занос не тратил скорость, и β в силовом заносе рос без
            # предела, а акселерометр не видел −r·vy (LOS-380).
            s.v += (long_accel - grade_accel + s.r * s.vy) * dt
            if not self._wheels_spinning:
                s.wheel_v = s.v

        delta = self._servo_angle(steering, dt)
        r_prev = s.r

        # Линеаризация боковой динамики ниже выведена для движения вперёд.
        # На малой скорости она вырождается (1/v), а на реверсе меняются роли
        # управляемой/неуправляемой осей. Пока reverse-ветка не идентифицирована,
        # используем там устойчивую кинематику.
        if self.dynamic and s.v >= _DYNAMIC_MIN_SPEED:
            lat_accel = self._step_dynamic(dt, delta, long_accel)
        elif self.dynamic and s.v > _KINEMATIC_MAX_SPEED and dt > 0.0:
            lat_accel = self._step_transition(dt, delta, long_accel)
        else:
            lat_accel = self._step_kinematic(dt, delta, long_accel)

        self._advance_pose(dt)

        return StepOutput(
            long_accel=long_accel,
            lat_accel=lat_accel,
            yaw_rate=s.r,
            speed=s.v,
            delta_rad=delta,
            wheel_speed=s.wheel_v,
            slip_ratio=self._slip_ratio(),
            yaw_accel=(s.r - r_prev) / dt if dt > 0.0 else 0.0,
        )

    def _advance_pose(self, dt: float) -> None:
        s = self.state
        s.psi += s.r * dt

        # Поворачиваем скорость из осей кузова (вперёд, влево) в мировые оси.
        cos_psi = math.cos(s.psi)
        sin_psi = math.sin(s.psi)
        s.x += (s.v * cos_psi - s.vy * sin_psi) * dt
        s.y += (s.v * sin_psi + s.vy * cos_psi) * dt

    def _motor_lag(self, dt: float, throttle: float) -> None:
        p, s = self.p, self.state
        if self.vesc is None:
            # Мотор: ускорение первого порядка + линейное сопротивление.
            # Точная дискретизация лага (устойчива при любом dt/τ, важно для fitting).
            a_cmd = self._motor_accel_cmd(throttle)
            s.accel += (a_cmd - s.accel) * (1.0 - math.exp(-dt / p.motor_tau))

    def _suspended_step(self, dt, throttle, steering, grade):
        limit = self.suspension.max_dt
        if self.vesc:
            us = round(dt * 1e6)
            if us < 1 or abs(us - dt * 1e6) > 1e-6 or limit < 1e-6:
                raise ValueError("Suspension and ESC require whole microseconds")
            count = math.ceil(us / int(limit * 1e6))
        else:
            count = math.ceil(dt / limit)
        if count > 128:
            raise ValueError("Suspension requires more than 128 substeps")
        if count == 1:
            return self._advance_four(dt, throttle, steering, grade, 0)
        before, motion, drive = (
            copy.copy(self.state),
            self.motion,
            copy.deepcopy(self.vesc),
        )
        leaves = []
        try:
            for i in range(count):
                duration = (
                    (us // count + (i < us % count)) / 1e6 if drive else dt / count
                )
                leaf = self._advance_four(duration, throttle, steering, grade, 0)
                leaves.extend(leaf.substeps or ((duration, leaf),))
        except Exception:
            vars(self.state).update(vars(before))
            self.motion, self.vesc = motion, drive
            raise
        return replace(
            leaf,
            long_accel=sum(t * o.long_accel for t, o in leaves) / dt,
            lat_accel=sum(t * o.lat_accel for t, o in leaves) / dt,
            yaw_accel=(leaf.yaw_rate - before.r) / dt,
            evaluations=sum(o.evaluations for _, o in leaves),
            residual=max(o.residual for _, o in leaves),
            substeps=tuple(leaves),
        )

    def _advance_four(self, dt: float, throttle: float, steering: float,
                      grade: float, depth: int) -> FourWheelOutput:
        # Keep the caller's VehicleState reference valid even on failed retries.
        before = copy.copy(self.state)
        motion = self.motion
        drive = copy.deepcopy(self.vesc) if self.vesc else None

        def restore():
            vars(self.state).update(vars(before))
            self.vesc = drive
            self.motion = motion

        try:
            if self._bench_nm is None:
                self._motor_lag(dt, throttle)
            return self._step_four(dt, throttle, steering, grade)
        except (
            four_wheel.ContactConvergenceError,
            VerticalError,
            shaft.ContactFailure,
        ):
            restore()
            if (
                not (
                    self.p.lateral_load_transfer
                    or self.suspension
                    or self.p.longitudinal_ns_m
                )
                or depth >= 3
            ):
                raise
            # The ESC clock advances only in whole microseconds.
            first_dt = second_dt = dt / 2
            if drive:
                us = round(dt * 1e6)
                if us < 2:
                    raise
                first_dt = (us // 2) / 1e6
                second_dt = (us - us // 2) / 1e6
                self.vesc = copy.deepcopy(drive)
        except Exception:
            restore()
            raise

        try:
            a = self._advance_four(first_dt, throttle, steering, grade, depth+1)
            b = self._advance_four(second_dt, throttle, steering, grade, depth+1)
        except Exception:
            restore()
            raise
        # The IMU sees the time-weighted force over the requested interval.
        frac = first_dt / dt
        return replace(
            b, long_accel=frac*a.long_accel + (1-frac)*b.long_accel,
            lat_accel=frac*a.lat_accel + (1-frac)*b.lat_accel,
            yaw_accel=(b.yaw_rate-before.r)/dt,
            evaluations=a.evaluations+b.evaluations,
            residual=max(a.residual,b.residual),
            substeps=(a.substeps or ((first_dt,a),)) + (b.substeps or ((second_dt,b),)))

    def _step_four(self, dt: float, throttle: float, steering: float,
                   grade_accel: float) -> FourWheelOutput:
        p, s = self.p, self.state
        delta = self._servo_angle(steering, dt)
        patches = four_wheel.geometry(p, delta)
        mu = self.local_mu if self.local_mu is not None else (
            (p.tire_mu if p.tire_mu > 0 else math.inf,) * 4)
        if self._bench_nm is not None:
            torque = self._bench_nm * shaft.Gears.from_params(p).ratio
            damping = 0.
        elif self.vesc:
            carrier = self._reference_speed(patches)
            if p.shaft_4wd:
                inertia = shaft.free_inertia(p)
            else:
                inertia = p.wheel_inertia_kg_m2 / sum(i.weight**2 for i in patches)
            torque = self.vesc.step(dt, throttle, carrier, inertia)
            damping = self.vesc.c.damping_ns_m
            if self.vesc.c.wheels_up:
                mu = (0.,) * 4
        else:
            torque = p.mass * p.wheel_radius_m * s.accel
            damping = p.mass * p.drag_coeff

        vertical = None
        if self.suspension:
            road0, road1 = self._road_at(0), self._road_at(dt)
            vertical = self.suspension.prepare(
                self.motion, dt, road0, road1, self._gn()
            )
        result = four_wheel.solve(
            p,
            dt,
            patches,
            s.omega,
            mu,
            (s.v, s.vy, s.r),
            torque,
            damping,
            (-grade_accel, self._bank_accel()),
            self._axle_loads,
            vertical,
            self.bench_normals,
        )
        if result.vertical:
            # Resolve touchdown/liftoff more closely than the modal time step.
            if dt > 0.0001251:
                a = self.suspension.n0 / self.suspension.kt
                start = a + road0 - self.motion.q[3:]
                end = a + road1 - result.vertical.motion.q[3:]
                if any((start > 0) != (end > 0)):
                    raise VerticalError("Refine contact transition")
            self.motion = result.vertical.motion
        contacts = result.contacts
        s.v, s.vy, s.r = result.velocity
        s.omega = tuple(i.omega for i in contacts)
        # Shaft telemetry uses the reference radius even when the front
        # tires differ. Keep local u for contact forces and per-wheel slip.
        if p.longitudinal_ns_m:
            s.wheel_v = p.wheel_radius_m * self._reference_speed(patches)
        else:
            s.wheel_v = four_wheel.weighted(patches, (i.u for i in contacts))
        vx = four_wheel.weighted(patches, (i.vx for i in contacts))
        worst = max(contacts, key=lambda i: abs(i.kappa))
        self._advance_pose(dt)
        fx, fy, mz = result.wrench
        return FourWheelOutput(
            fx/p.mass, fy/p.mass, s.r, s.v, delta, s.wheel_v,
            four_wheel.slip(s.wheel_v, vx), mz/p.Iz, contacts,
            abs(worst.kappa), worst.patch.name, result.residual, result.evaluations,
            result.transfer, result.vertical, result.driveline)

    # ── Сцепление (LOS-370) ──────────────────────────────────────────────────
    def _axle_loads(self, drive_accel: float = 0.0) -> tuple[float, float]:
        """Реакции осей [Н] при фактической силе шин m·drive_accel (LOS-581)."""
        p = self.p
        weight = (p.mass * p.gravity_ms2 * math.cos(self.slope_rad)
                  * math.cos(self.bank_rad))
        L = p.com_a + p.com_b
        front = weight * p.com_b / L
        rear = weight * p.com_a / L
        # До отрыва колёс. На границе убираем погрешность округления.
        transfer = p.mass * drive_accel * (p.com_height_m / L)
        transfer = max(-rear, min(front, transfer))
        return front - transfer, rear + transfer

    def _drive_shares(self) -> tuple[float, float]:
        front = min(max(self.p.drive_front_share, 0.0), 1.0)
        return front, 1.0 - front

    def _traction_limits(self) -> tuple[float, float]:
        """Интервал продольной specific force [м/с²] с учётом переноса.

        Для Fx = d·Q, Q ≥ 0, подставляем реакции в |Fi| ≤ μ·Ni.
        У нагружаемой оси коэффициент при Q может стать неположительным:
        тогда она не ограничивает тягу. Разгружаемая ограничивает Q
        даже при нулевой доле тяги (граница потери контакта).
        """
        p = self.p
        nf, nr = self._axle_loads()
        sf, sr = self._drive_shares()
        mu = p.tire_mu
        k = p.com_height_m / (p.com_a + p.com_b)

        def limit(direction: float) -> float:
            bounds = []
            cf = sf + direction * mu * k
            cr = sr - direction * mu * k
            if cf > 0.0:
                bounds.append(mu * nf / cf)
            if cr > 0.0:
                bounds.append(mu * nr / cr)
            if k > 0.0:
                bounds.append((nf if direction > 0 else nr) / k)
            return min(bounds) / p.mass

        positive = limit(1.0)
        negative = limit(-1.0) if k else positive
        return -negative, positive

    def _traction_limited_accel(self, dt: float, grade_accel: float) -> float:
        """Продольная specific force корпуса с учётом предела сцепления.

        Сопротивление drag_coeff — противо-ЭДС мотора, оно тормозит колёса,
        поэтому шина передаёт чистую тягу accel − drag·wheel_v. Пока она в
        пределе μ·N, колёса катятся без проскальзывания (wheel_v = v). Сверх
        предела колёса срываются: корпус тянет сила трения скольжения, а
        остаток тяги раскручивает колёса, пока противо-ЭДС не уравняет её с
        трением. Сцепление возвращается, когда корпус догнал колёса к концу
        шага (скорость корпуса после интегрирования, с учётом склона и связи
        r·vy, как в step()).
        """
        p = self.p
        s = self.state
        if p.tire_mu <= 0.0:
            self._wheels_spinning = False
            return s.accel - p.drag_coeff * s.v
        low, high = self._traction_limits()
        if not self._wheels_spinning:
            demand = s.accel - p.drag_coeff * s.v
            if low <= demand <= high:
                return demand
            self._wheels_spinning = True
            self._spin_dir = 1.0 if demand > 0.0 else -1.0
            s.wheel_v = s.v
        friction = high if self._spin_dir > 0 else low
        s.wheel_v += ((s.accel - p.drag_coeff * s.wheel_v - friction)
                      * _WHEEL_SPIN_GAIN * dt)
        v_next = s.v + (friction - grade_accel + s.r * s.vy) * dt
        if (s.wheel_v - v_next) * self._spin_dir <= 0.0:
            self._wheels_spinning = False  # корпус догнал колёса — сцепление
            return max(low, min(high, s.accel - p.drag_coeff * s.v))
        return friction

    def _bank_accel(self) -> float:
        """Боковая составляющая тяжести [м/с², по Y корпуса] (LOS-386)."""
        return -self.p.gravity_ms2 * math.sin(self.bank_rad)

    def _slip_ratio(self) -> float:
        s = self.state
        ref = max(abs(s.wheel_v), abs(s.v))
        if ref < 0.1:
            return 0.0
        return (s.wheel_v - s.v) / ref

    def _lateral_capacity(self, drive_accel: float) -> tuple[float, float]:
        """Боковой предел осей [Н] по эллипсу трения sqrt((μN)² − Fx²).

        Fx оси — её доля продольной силы, переданной корпусу. При пробуксовке
        это трение скольжения на пределе, поэтому упёршаяся ось почти не
        держит вбок, а вторая сохраняет остаток эллипса. Сумма сил оси не
        выходит за μ·N, и на срыве колёс предел непрерывен.
        """
        p = self.p
        caps = []
        for n, share in zip(self._axle_loads(drive_accel), self._drive_shares()):
            grip = p.tire_mu * n
            fx = p.mass * drive_accel * share
            caps.append(math.sqrt(max(grip * grip - fx * fx, 0.0)))
        return caps[0], caps[1]

    def _step_kinematic(self, dt: float, delta: float,
                        drive_accel: float = 0.0) -> float:
        s = self.state
        s.r = self._kinematic_rate(delta, drive_accel)
        s.vy = 0.0
        # Кинематика не сносит корпус вбок: шины держат и тяжесть склона.
        return s.v * s.r - self._bank_accel()

    def _kinematic_rate(self, delta: float, drive_accel: float) -> float:
        p = self.p
        v = self.state.v
        r = v * math.tan(delta) / p.wheelbase_L
        lat_accel = v * r
        if p.tire_mu > 0.0:
            # Предел сцепления (LOS-370): сверх суммарной боковой силы осей
            # машина не поворачивает круче — снос (недостаточная поворачиваемость).
            cap = sum(self._lateral_capacity(drive_accel)) / p.mass
            if abs(lat_accel) > cap:
                r *= cap / abs(lat_accel)
        return r

    def _step_transition(self, dt: float, delta: float, drive_accel: float) -> float:
        """Неявная релаксация к кинематике при малой скорости (LOS-580)."""
        s = self.state
        vy0, r0 = s.vy, s.r
        width = _DYNAMIC_MIN_SPEED - _KINEMATIC_MAX_SPEED
        u = (s.v - _KINEMATIC_MAX_SPEED) / width
        w = u * u * (3.0 - 2.0 * u)

        # Для x = (vy, r) решаем за один шаг
        # (x − x0)/dt = w f_dyn(x) + k (x_kin − x), k = (1−w)/(τ w).
        # Перенос k x влево даёт тот же backward Euler с другим правым
        # столбцом и шагом. Умножаем на w, чтобы не делить на малый вес.
        keep = w / (w + dt * (1.0 - w) / _RELAX_TAU)
        # Когда за тик исчезает >99% памяти, плавно переходим к той же
        # проекции vy0 → 0, что и в кинематике. Иначе при произвольном
        # начальном vy на нижней границе останется ступень −vy0/dt.
        if keep < 0.01:
            t = keep / 0.01
            vy0 *= t * t * (3.0 - 2.0 * t)

        r_kin = self._kinematic_rate(delta, drive_accel)
        s.vy = keep * vy0
        s.r = keep * r0 + (1.0 - keep) * r_kin
        self._step_dynamic(dt * w * keep, delta, drive_accel)

        # Силу и момент релаксации должны обеспечить те же две оси.
        # F = Ff + Fr, M = a·Ff − b·Fr. Ограничиваем их совместно,
        # затем восстанавливаем скорости в том же неявном временном слое.
        p = self.p
        g_lat = self._bank_accel()
        ay = (s.vy - vy0) / dt + s.v * s.r - g_lat
        if p.tire_mu > 0.0:
            cap_f, cap_r = self._lateral_capacity(drive_accel)
            a, b = p.com_a, p.com_b
            force = p.mass * ay
            moment = p.Iz * (s.r - r0) / dt
            front = (b * force + moment) / (a + b)
            rear = (a * force - moment) / (a + b)
            if abs(front) > cap_f or abs(rear) > cap_r:
                front = _clamp(front, cap_f)
                rear = _clamp(rear, cap_r)
                ay = (front + rear) / p.mass
                s.r = r0 + dt * (a * front - b * rear) / p.Iz
                s.vy = vy0 + dt * (ay + g_lat - s.v * s.r)
        return ay

    def _step_dynamic(self, dt: float, delta: float,
                      drive_accel: float = 0.0) -> float:
        p = self.p
        s = self.state
        v = s.v

        if p.tire_mu <= 0.0:
            return self._solve_lateral(dt, delta, v, p.Caf, p.Car)
        caps = self._lateral_capacity(drive_accel)
        if p.tire_shape_c:
            self.lateral_stats = lateral.Diagnostics()
            s.vy, s.r, ay = lateral.solve(
                p, dt, v, s.vy, s.r, delta, self._bank_accel(), caps,
                self.lateral_stats, self._axle_curve)
            return ay
        return self._solve_lateral_saturated(dt, delta, v, caps)

    _axle_curve = staticmethod(lateral.axle_force)

    def _solve_lateral_saturated(self, dt: float, delta: float, v: float,
                                 caps: tuple[float, float]) -> float:
        """Неявный шаг с насыщенными шинами F = clamp(C·α, ±F_max) (LOS-370).

        Сила оси кусочно-линейна по состоянию, поэтому при заданном режиме
        каждой оси (линейный / упёрся в +F_max / в −F_max) шаг backward Euler —
        линейная система 2x2. Перебираются 9 режимов, принимается тот, чей
        результат с ним согласован: решение точное, без итераций, при любом
        dt. Если согласованного режима нет (не встречалось в прогонах), берётся
        режим с наименьшей невязкой.
        """
        p = self.p
        s = self.state
        a, b = p.com_a, p.com_b
        cap_f, cap_r = caps
        vy0, r0 = s.vy, s.r
        g_lat = self._bank_accel()
        best = None
        for mode_f, mode_r in itertools.product((0, 1, -1), repeat=2):
            # Ось в режиме 0: F = C·α; в режиме ±1: F = ±F_max (k = 0).
            kf = p.Caf if mode_f == 0 else 0.0
            kr = p.Car if mode_r == 0 else 0.0
            ff = mode_f * cap_f
            fr = mode_r * cap_r
            m11 = 1.0 + dt * (kf + kr) / (p.mass * v)
            m12 = dt * ((a * kf - b * kr) / (p.mass * v) + v)
            m21 = dt * (a * kf - b * kr) / (p.Iz * v)
            m22 = 1.0 + dt * (a * a * kf + b * b * kr) / (p.Iz * v)
            q1 = vy0 + dt * ((kf * delta + ff + fr) / p.mass + g_lat)
            q2 = r0 + dt * (a * (kf * delta + ff) - b * fr) / p.Iz
            det = m11 * m22 - m12 * m21
            vy = (q1 * m22 - m12 * q2) / det
            r = (m11 * q2 - m21 * q1) / det
            fy_f = kf * (delta - (vy + a * r) / v) + ff
            fy_r = kr * (-(vy - b * r) / v) + fr
            # Невязка: насколько сила режима расходится с кривой шины.
            err = (abs(fy_f - _clamp(p.Caf * (delta - (vy + a * r) / v), cap_f))
                   + abs(fy_r - _clamp(p.Car * (-(vy - b * r) / v), cap_r)))
            if best is None or err < best[0]:
                best = (err, vy, r, (fy_f + fy_r) / p.mass)
            if err <= 1e-9 * (1.0 + cap_f + cap_r):
                break
        _, s.vy, s.r, lat_accel = best
        return lat_accel

    def _solve_lateral(self, dt: float, delta: float, v: float,
                       Caf: float, Car: float) -> float:
        p = self.p
        s = self.state
        # Линейный велосипед имеет вид x_dot = A*x + B*delta, x=[vy, r].
        # Явный Euler расходится при больших dt и около нижнего порога скорости,
        # особенно во время тысяч прогонов fitting. Backward Euler требует лишь
        # решения 2x2 и A-stable для затухающей forward-динамики.
        a11 = -(Caf + Car) / (p.mass * v)
        a12 = (-p.com_a * Caf + p.com_b * Car) / (p.mass * v) - v
        a21 = (-p.com_a * Caf + p.com_b * Car) / (p.Iz * v)
        a22 = -(p.com_a**2 * Caf + p.com_b**2 * Car) / (p.Iz * v)

        q1 = s.vy + dt * (Caf / p.mass * delta + self._bank_accel())
        q2 = s.r + dt * p.com_a * Caf / p.Iz * delta
        m11 = 1.0 - dt * a11
        m12 = -dt * a12
        m21 = -dt * a21
        m22 = 1.0 - dt * a22
        det = m11 * m22 - m12 * m21

        vy = (q1 * m22 - m12 * q2) / det
        r = (m11 * q2 - m21 * q1) / det
        s.vy = vy
        s.r = r

        # Боковая specific force равна сумме сил шин / mass. Силы считаются по
        # состоянию в конце неявного шага, согласованно с интегратором.
        alpha_f = delta - (vy + p.com_a * r) / v
        alpha_r = -(vy - p.com_b * r) / v
        return (Caf * alpha_f + Car * alpha_r) / p.mass


def _clamp(x: float, limit: float) -> float:
    return max(-limit, min(limit, x))
