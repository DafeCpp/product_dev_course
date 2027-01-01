"""LOS-590: implicit double-track dynamics. SI, chassis +Y left, FL FR RL RR."""

import math
from collections.abc import Callable
from dataclasses import dataclass

from .lateral import axle_force
from .sim_params import SimParams

NAMES = ("FL", "FR", "RL", "RR")
TOL = 1e-9  # N, N m


def slip(u: float, vx: float) -> float:
    scale = max(abs(u), abs(vx))
    return (u - vx) / scale if scale >= 0.1 else 0.0


@dataclass(frozen=True)
class Patch:
    name: str
    x: float
    y: float
    delta: float
    weight: float
    stiffness: float

    def velocity(self, v, vy, r):
        c, s = math.cos(self.delta), math.sin(self.delta)
        a, b = v - r * self.y, vy + r * self.x
        return c * a + s * b, c * b - s * a

    def wrench(self, fx, fy):
        c, s = math.cos(self.delta), math.sin(self.delta)
        x, y = c * fx - s * fy, s * fx + c * fy
        return x, y, self.x * y - self.y * x


def geometry(p: SimParams, delta: float) -> tuple[Patch, ...]:
    t = math.tan(delta)
    patches = []
    for i, name in enumerate(NAMES):
        front = i < 2
        y = (p.front_track_m if front else p.rear_track_m) * (
            0.5 if i % 2 == 0 else -0.5
        )
        angle = math.atan2(t, 1 - y * t / p.wheelbase_L) if p.ackermann else delta
        share = p.drive_front_share if front else 1 - p.drive_front_share
        patches.append(
            Patch(
                name,
                p.com_a if front else -p.com_b,
                y,
                angle if front else 0.0,
                share / 2,
                (p.Caf if front else p.Car) / 2,
            )
        )
    return tuple(patches)


@dataclass(frozen=True)
class Contact:
    patch: Patch
    omega: float
    u: float
    vx: float
    vy: float
    slip_speed: float
    kappa: float
    alpha: float
    mu: float
    normal: float
    fx: float
    fy: float
    torque: float
    mode: str


@dataclass(frozen=True)
class Solution:
    velocity: tuple[float, float, float]
    contacts: tuple[Contact, ...]
    wrench: tuple[float, float, float]
    residual: float
    evaluations: int


def weighted(patches, values):
    return math.fsum(p.weight * v for p, v in zip(patches, values, strict=True))


def solve(
    p: SimParams,
    dt: float,
    patches: tuple[Patch, ...],
    omega: tuple[float, ...],
    mu: tuple[float, ...],
    velocity: tuple[float, float, float],
    torque: float,
    damping: float,
    gravity: tuple[float, float],
    axle_loads: Callable[[float], tuple[float, float]],
) -> Solution:
    """Eliminate four spins analytically, solve just three total wrench equations."""
    from scipy.optimize import root

    radius = p.wheel_radius_m
    mass = p.wheel_inertia_kg_m2 / radius**2
    v0, y0, r0 = velocity
    gx, gy = gravity
    rows = tuple(zip(patches, omega, mu, strict=True))

    def evaluate(wrench, snapshot=False):
        fx_total, fy_total, mz = map(float, wrench)
        r = r0 + dt * mz / p.Iz
        # Backward Euler for the skew-symmetric transport term, also in reverse.
        a = dt * r
        xfree = v0 + dt * (gx + fx_total / p.mass)
        yfree = y0 + dt * (gy + fy_total / p.mass)
        v = (xfree + a * yfree) / (1 + a * a)
        y = (yfree - a * xfree) / (1 + a * a)
        loads = axle_loads(fx_total / p.mass)
        forces = []
        contacts = []
        for patch, w, friction in rows:
            vx, vy = patch.velocity(v, y, r)
            normal = loads[0 if patch.x > 0 else 1] / 2
            limit = friction * normal if normal > 0 else 0.0
            drive = patch.weight * torque
            drag = patch.weight * damping
            # Required force for rolling at the *unknown end-of-step* velocity.
            demand = mass * (radius * w - vx) / dt + drive / radius - drag * vx
            fx = min(limit, max(-limit, demand))
            reserve = math.sqrt(max(0.0, (limit - abs(fx)) * (limit + abs(fx))))
            alpha = math.atan2(-vy, max(abs(vx), 0.1))
            if p.tire_shape_c and math.isfinite(reserve):
                fy, _ = axle_force(alpha, patch.stiffness, reserve, p.tire_shape_c)
            else:
                fy = min(reserve, max(-reserve, patch.stiffness * alpha))
            forces.append(patch.wrench(fx, fy))
            if snapshot:
                u = vx + dt * (demand - fx) / (mass + dt * drag)
                mode = "free" if not limit else ("roll" if fx == demand else "slide")
                contacts.append(
                    Contact(
                        patch,
                        u / radius,
                        u,
                        vx,
                        vy,
                        u - vx,
                        slip(u, vx),
                        alpha,
                        friction,
                        normal,
                        fx,
                        fy,
                        drive,
                        mode,
                    )
                )
        actual = tuple(map(math.fsum, zip(*forces)))
        error = tuple(x - f for x, f in zip(wrench, actual))
        if snapshot:
            return Solution(
                (v, y, r), tuple(contacts), actual, max(map(abs, error)), evaluations
            )
        return error

    # MINPACK's progress flag alone can report success on a friction boundary.
    # Retry from the explicit estimate, then fail visibly rather than apply
    # a non-conservative partial update.
    evaluations = 0
    zero = (0.0, 0.0, 0.0)
    explicit = tuple(-x for x in evaluate(zero))
    for scale in (0.0, 1.0, 0.5, 1.5, -1.0):
        seed = tuple(scale * x for x in explicit)
        result = root(evaluate, seed, options={"maxfev": 100, "xtol": 1e-11})
        evaluations += result.nfev
        answer = evaluate(result.x, True)
        if math.isfinite(answer.residual) and answer.residual <= TOL:
            return answer
    raise RuntimeError(f"LOS-590: dt={dt}, wrench residual={answer.residual}")
