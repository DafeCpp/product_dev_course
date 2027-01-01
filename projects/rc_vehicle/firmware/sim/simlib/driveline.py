"""LOS-593. Rigid 4WD with identical final drives and two open differentials.

All signs are forward-positive. The first independent speed is expressed
at the carriers (shaft/final), the other two are half-differences.
"""

import math
from dataclasses import dataclass, replace

import numpy as np

from .sim_params import SimParams
from .vesc_config import HIMOTO_SIL, VescConfig

B = np.array([[1.0, 1.0, 0.0], [1.0, -1.0, 0.0], [1.0, 0.0, 1.0], [1.0, 0.0, -1.0]])


@dataclass(frozen=True)
class Gears:
    primary: float
    final: float

    @property
    def ratio(self):
        return self.primary * self.final

    @classmethod
    def from_params(cls, p: SimParams):
        if not min(p.spur_teeth, p.pinion_teeth, p.ring_teeth, p.drive_teeth):
            raise ValueError("Missing gear teeth")
        return cls(p.spur_teeth / p.pinion_teeth, p.ring_teeth / p.drive_teeth)


def catalog_vesc(p: SimParams) -> VescConfig:
    """VESC owns the ideal torque conversion. Mechanics owns all gear losses."""
    return replace(
        HIMOTO_SIL,
        gear_ratio=Gears.from_params(p).ratio,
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


def speeds(gears: Gears, omega) -> Speeds:
    fl, fr, rl, rr = omega
    f, r = (fl + fr) / 2, (rl + rr) / 2
    mismatch = gears.final * (f - r)
    if not math.isfinite(mismatch) or abs(mismatch) > 1e-8:
        raise ValueError(f"Incompatible rigid shaft speeds: {mismatch} rad/s")
    shaft = gears.final * (f + r) / 2
    motor = gears.primary * shaft
    return Speeds(
        tuple(omega),
        (f, r),
        shaft,
        motor,
        motor * 60 / math.pi,
        (fl - fr, rl - rr),
        mismatch,
    )


def common_inertia(p: SimParams) -> float:
    """Common rotating inertia reflected to the carrier, excludes wheels."""
    g = Gears.from_params(p)
    return (
        p.rotor_inertia * g.ratio**2
        + p.shaft_inertia * g.final**2
        + 2 * p.carrier_inertia
    )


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
            self.initial = np.array(
                [state.shaft / g.final, state.delta[0] / 2, state.delta[1] / 2]
            )
            self.mass = np.array([4 * j + common_inertia(p), 2 * j, 2 * j])
            damping = np.array(
                [
                    g.final**2 * p.shaft_damping,
                    4 * p.diff_damping_front,
                    4 * p.diff_damping_rear,
                ]
            )
            applied = np.array([torque, 0.0, 0.0])
            self.map = B
        else:
            # Matched tire law for comparison with the independent divider.
            self.initial = np.array(omega)
            self.mass = np.full(4, j)
            damping = np.zeros(4)
            share = p.drive_front_share
            applied = torque * np.array([share, share, 1 - share, 1 - share]) / 2
            self.map = np.eye(4)
        rb = self.radius[:, None] * self.map
        effective = self.mass + dt * damping
        self.free = (self.mass * self.initial + dt * applied) / effective
        self.response = (dt / effective[:, None]) * rb.T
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
        output = self.p.wheel_inertia_kg_m2 * (self.map @ alpha) + self.radius * fx
        if not self.p.shaft_4wd:
            return omega, output, None
        p, g = self.p, self.gears
        end = speeds(g, omega)
        front, rear = output.reshape(2, 2).sum(axis=1)
        inputs = (
            (front + p.carrier_inertia * alpha[0]) / g.final,
            (rear + p.carrier_inertia * alpha[0]) / g.final,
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
            float(self.mass @ np.square(nu)) / 2,
            abs(error),
            end.shaft / g.final * p.wheel_radius_m - body_speed,
        )
        return omega, output, info
