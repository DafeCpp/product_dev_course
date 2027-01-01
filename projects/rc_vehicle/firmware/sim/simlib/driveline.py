"""LOS-593/595. Rigid 4WD with two axle differentials.

All signs are forward-positive. The first independent speed is expressed
at the front carrier (shaft/front final), the other two are half-differences.
"""

import math
from dataclasses import dataclass, replace

import numpy as np

from .sim_params import SimParams
from .vesc_config import HIMOTO_SIL, VescConfig, hsp_bench


@dataclass(frozen=True)
class Gears:
    primary: float
    final: float
    rear: float
    pole_pairs: int
    lock_front: bool
    lock_rear: bool

    @property
    def ratios(self):
        return self.ratio, self.primary * self.rear

    @property
    def k(self):
        """Rear carrier speed per unit front carrier speed."""
        return self.final / self.rear

    @property
    def ratio(self):
        return self.primary * self.final

    @classmethod
    def from_params(cls, p: SimParams):
        if not min(p.spur_teeth, p.pinion_teeth, p.ring_teeth, p.drive_teeth):
            raise ValueError("Missing gear teeth")
        front = p.ring_teeth / p.drive_teeth
        rear = p.rear_ring_teeth / p.rear_drive_teeth if p.rear_drive_teeth else front
        return cls(
            p.spur_teeth / p.pinion_teeth,
            front,
            rear,
            int(p.motor_pole_pairs),
            bool(p.lock_front),
            bool(p.lock_rear),
        )


def catalog_vesc(p: SimParams) -> VescConfig:
    """VESC owns the ideal torque conversion. Mechanics owns all gear losses."""
    g = Gears.from_params(p)
    if g.pole_pairs == 1:
        return hsp_bench(g.ratio)
    if g.pole_pairs != HIMOTO_SIL.pole_pairs:
        raise ValueError("No matching catalog motor, supply an explicit VescConfig")
    return replace(
        HIMOTO_SIL,
        gear_ratio=g.ratio,
        efficiency=1.0,
        damping_ns_m=0.0,
    )


@dataclass(frozen=True)
class Speeds:
    wheels: tuple[float, ...]
    carriers: tuple[float, float]
    shaft: float
    motor: float
    erpm: float
    delta: tuple[float, float]
    mismatch: float

    @property
    def modes(self):
        # Keep LOS-593 delta (L-R) for existing logs.
        return tuple(-x / 2 for x in self.delta)


def speeds(gears: Gears, omega) -> Speeds:
    fl, fr, rl, rr = omega
    f, r = (fl + fr) / 2, (rl + rr) / 2
    if (gears.lock_front and fl != fr) or (gears.lock_rear and rl != rr):
        raise ValueError("Incompatible locked differential speeds")
    mismatch = gears.final * f - gears.rear * r
    if not math.isfinite(mismatch) or abs(mismatch) > 1e-8:
        raise ValueError(f"Incompatible rigid shaft speeds: {mismatch} rad/s")
    shaft = gears.final * f
    motor = gears.primary * shaft
    return Speeds(
        tuple(omega),
        (f, r),
        shaft,
        motor,
        motor * gears.pole_pairs * 30 / math.pi,
        (fl - fr, rl - rr),
        mismatch,
    )


def common_inertia(p: SimParams) -> float:
    """Common rotating inertia reflected to the carrier, excludes wheels."""
    g = Gears.from_params(p)
    return (
        p.rotor_inertia * g.ratio**2
        + p.shaft_inertia * g.final**2
        + (1 + g.k**2) * p.carrier_inertia
    )


def modes(p, g):
    """Project physical wheel inertias onto the free modes only."""
    active = [True, not g.lock_front, not g.lock_rear]
    a = np.array([[1.0, -1, 0], [1.0, 1, 0], [g.k, 0, -1], [g.k, 0, 1]])[:, active]
    j = p.wheel_inertia_kg_m2 * np.array(
        [p.inertia_scale_fl, p.inertia_scale_fr, p.inertia_scale_rl, p.inertia_scale_rr]
    )
    mass = a.T @ (j[:, None] * a)
    mass[0, 0] += common_inertia(p)
    return active, a, j, mass


def free_inertia(p):
    """Apparent braking inertia including coupling to free differential modes."""
    mass = modes(p, Gears.from_params(p))[3]
    return 1 / np.linalg.inv(mass)[0, 0]


@dataclass(frozen=True)
class Balance:
    speeds: Speeds
    ratio: float
    motor_nm: float
    shaft_nm: float
    inputs: tuple[float, float]  # entering front and rear final gears
    outputs: tuple[float, ...]  # individual half-shafts
    reaction: float  # signed transfer relative to equal branches at shaft
    motor_w: float
    branch_w: tuple[float, float]
    loss_w: float
    kinetic_j: float
    residual: float
    speed_error: float

    @property
    def circulating_w(self):
        f, r = self.branch_w
        return min(abs(f), abs(r)) if f * r < 0 else 0.0

    @property
    def front_share(self):
        total = sum(self.inputs)
        return self.inputs[0] / total if abs(total) > 1e-9 else None


class ContactFailure(RuntimeError):
    """The bounded longitudinal force solve needs a smaller step."""


def bounded(matrix, rhs, limit):
    """Strictly convex box QP. Solve on free wheels, release wrong-sign bounds."""
    fixed = limit == 0
    x = np.zeros(4)
    for _ in range(32):
        free = ~fixed
        if free.any():
            dx = np.zeros(4)
            dx[free] = np.linalg.solve(matrix[free][:, free], (rhs - matrix @ x)[free])
            # Follow the feasible segment up to its first bound.
            hit = free & (abs(x + dx) > limit)
            if hit.any():
                ids = np.flatnonzero(hit)
                ratios = (np.copysign(limit[hit], dx[hit]) - x[hit]) / dx[hit]
                j = ratios.argmin()
                x += max(0.0, ratios[j]) * dx
                i = ids[j]
                fixed[i] = True
                x[i] = math.copysign(limit[i], dx[i])
                continue
            x += dx
        wrong = np.sign(x) * (matrix @ x - rhs)
        wrong[free] = 0
        if max(wrong) <= 1e-12:
            return x
        fixed[wrong.argmax()] = False
    raise ContactFailure("Longitudinal contact active set did not converge")


class Rotation:
    """One pure implicit rotation step. Input is total carrier-equivalent Nm."""

    def __init__(self, p: SimParams, omega, dt: float, torque: float):
        self.p = p
        self.dt = dt
        self.torque = torque
        self.radius = p.wheel_radius_m * np.array(
            [p.front_radius_scale] * 2 + [1.0] * 2
        )
        j = p.wheel_inertia_kg_m2
        if p.shaft_4wd:
            self.gears = g = Gears.from_params(p)
            state = speeds(g, omega)
            active, self.map, self.j, self.mass = modes(p, g)
            self.initial = np.array([state.carriers[0], *state.modes])[active]
            damping = np.array(
                [
                    g.final**2 * p.shaft_damping,
                    4 * p.diff_damping_front,
                    4 * p.diff_damping_rear,
                ]
            )[active]
            applied = np.array([torque, 0.0, 0.0])[active]
        else:
            # Matched tire law for comparison with the independent divider.
            self.initial = np.array(omega)
            self.j = np.full(4, j)
            self.mass = np.diag(self.j)
            damping = np.zeros(4)
            share = p.drive_front_share
            applied = torque * np.array([share, share, 1 - share, 1 - share]) / 2
            self.map = np.eye(4)
        rb = self.radius[:, None] * self.map
        effective = self.mass + dt * np.diag(damping)
        self.free = np.linalg.solve(effective, self.mass @ self.initial + dt * applied)
        self.response = np.linalg.solve(effective, dt * rb.T)
        self.free_u = rb @ self.free
        # Fx = clip(C*(Rω - vx), ±μN). 1/C resolves the redundant rolling
        # constraint and admits finite scrub even without a Coulomb cap.
        self.matrix = rb @ self.response + np.eye(4) / p.longitudinal_ns_m

    def contact(self, vx, limit):
        return bounded(self.matrix, self.free_u - vx, limit)

    def finish(self, fx, body_speed):
        """Recover branch reactions from actual road torques and accelerations."""
        nu = self.free - self.response @ fx
        omega = self.map @ nu
        alpha = (nu - self.initial) / self.dt
        output = self.j * (self.map @ alpha) + self.radius * fx
        if not self.p.shaft_4wd:
            return omega, output, None
        p, g = self.p, self.gears
        end = speeds(g, omega)
        front, rear = output.reshape(2, 2).sum(axis=1)
        inputs = (
            (front + p.carrier_inertia * alpha[0]) / g.final,
            (rear + p.carrier_inertia * alpha[0] * g.k) / g.rear,
        )
        shaft_nm = self.torque / g.final
        error = shaft_nm - sum(inputs) - p.shaft_damping * end.shaft
        error -= (p.shaft_inertia + p.rotor_inertia * g.primary**2) * alpha[0] * g.final
        losses = (
            p.shaft_damping * end.shaft**2
            + p.diff_damping_front * end.delta[0] ** 2
            + p.diff_damping_rear * end.delta[1] ** 2
        )
        info = Balance(
            end,
            g.ratio,
            self.torque / g.ratio,
            shaft_nm,
            inputs,
            tuple(output),
            (inputs[0] - inputs[1]) / 2,
            shaft_nm * end.shaft,
            tuple(t * end.shaft for t in inputs),
            losses,
            float(nu @ self.mass @ nu) / 2,
            abs(error),
            end.shaft / g.final * p.wheel_radius_m - body_speed,
        )
        return omega, output, info
