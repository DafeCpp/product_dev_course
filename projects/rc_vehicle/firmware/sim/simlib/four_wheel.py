"""LOS-590: implicit double-track dynamics. SI, chassis +Y left, FL FR RL RR."""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .driveline import Balance, Rotation
from .lateral import axle_force
from .load_transfer import LoadTransfer, distribute
from .sim_params import SimParams
from .suspension import Midpoint, Response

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
        share = (
            0.5
            if p.shaft_4wd
            else (p.drive_front_share if front else 1 - p.drive_front_share)
        )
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
    lateral_capacity: float  # remaining after Fx, before applying Fy


@dataclass(frozen=True)
class Solution:
    velocity: tuple[float, float, float]
    contacts: tuple[Contact, ...]
    wrench: tuple[float, float, float]
    residual: float
    evaluations: int
    transfer: LoadTransfer | None
    vertical: Response | None = None
    driveline: Balance | None = None


class ContactConvergenceError(RuntimeError):
    """Retryable failure of the simultaneous contact solve."""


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
    vertical: Midpoint | None = None,
    prescribed: tuple[float, ...] | None = None,
) -> Solution:
    """Eliminate four spins analytically, solve just three total wrench equations."""
    from scipy.optimize import root

    radius = p.wheel_radius_m
    mass = p.wheel_inertia_kg_m2 / radius**2
    v0, y0, r0 = velocity
    gx, gy = gravity
    rows = tuple(
        (NAMES.index(patch.name), patch, w, friction)
        for patch, w, friction in zip(patches, omega, mu, strict=True)
    )

    rotation = None
    if p.longitudinal_ns_m:
        # The drivetrain always uses FL FR RL RR regardless of patch order.
        ordered = sorted(rows, key=lambda row: row[0])
        rotation = Rotation(p, [row[2] for row in ordered], dt, torque)
    if prescribed is not None and (
        vertical
        or len(prescribed) != 4
        or not all(0 <= n < math.inf for n in prescribed)
    ):
        raise ValueError("Invalid bench loads or simultaneous suspension")
    # Exact lateral static equilibrium on a pure bank with straight wheels.
    # At zero slip angle the regularized rolling law would require creep.
    # Distribute the holding force in proportion to support (zero yaw moment).
    hold = None
    if (
        (p.lateral_load_transfer or vertical is not None)
        and prescribed is None
        and gy
        and not gx
        and not torque
        and not any(velocity)
        and not any(omega)
        and not any(patch.delta for patch in patches)
    ):
        nf, nr = axle_loads(0.0)
        if vertical is not None:
            static = vertical.solve(0.0, -p.mass * gy)
            # Holding proportional to support is yaw-free only at static trim.
            if abs(sum(static[:2]) - nf) + abs(sum(static[2:]) - nr) > 1e-10:
                nf = nr = 0.0
        if nf + nr > 0 and min(mu) * (nf + nr) >= abs(p.mass * gy):
            hold = -p.mass * gy / (nf + nr)

    def evaluate(wrench, snapshot=False):
        fx_total, fy_total, mz = map(float, wrench)
        r = r0 + dt * mz / p.Iz
        # Backward Euler for the skew-symmetric transport term, also in reverse.
        a = dt * r
        xfree = v0 + dt * (gx + fx_total / p.mass)
        yfree = 0.0 if hold is not None else y0 + dt * (gy + fy_total / p.mass)
        v = (xfree + a * yfree) / (1 + a * a)
        y = (yfree - a * xfree) / (1 + a * a)
        loads = None
        if prescribed is not None:
            normals = prescribed
        elif vertical is None:
            loads = distribute(p, *axle_loads(fx_total / p.mass), fy_total)
            normals = loads.normals
        else:
            normals = vertical.solve(fx_total, fy_total)
        info = None
        if rotation:
            local = np.array([patch.velocity(v, y, r)[0] for _, patch, _, _ in ordered])
            bounds = np.array(
                [
                    friction * normals[i] if normals[i] > 0 else 0.0
                    for i, _, _, friction in ordered
                ]
            )
            longitudinal = rotation.contact(local, bounds)
            if snapshot:
                spin, side, info = rotation.finish(longitudinal, v)
        forces = []
        contacts = []
        for index, patch, w, friction in rows:
            vx, vy = patch.velocity(v, y, r)
            normal = float(normals[index])
            limit = friction * normal if normal > 0 else 0.0
            if rotation:
                fx = float(longitudinal[index])
            else:
                drive = patch.weight * torque
                drag = patch.weight * damping
                # Required force for rolling at the *unknown end-of-step* velocity.
                demand = mass * (radius * w - vx) / dt + drive / radius - drag * vx
                fx = min(limit, max(-limit, demand))
            reserve = math.sqrt(max(0.0, (limit - abs(fx)) * (limit + abs(fx))))
            alpha = math.atan2(-vy, max(abs(vx), 0.1))
            if hold is not None:
                fy = hold * normal
            elif p.tire_shape_c and math.isfinite(reserve):
                fy, _ = axle_force(alpha, patch.stiffness, reserve, p.tire_shape_c)
            else:
                fy = min(reserve, max(-reserve, patch.stiffness * alpha))
            forces.append(patch.wrench(fx, fy))
            if snapshot:
                if rotation:
                    drive = float(side[index])
                    angular = float(spin[index])
                    u = float(rotation.radius[index]) * angular
                    mode = (
                        "free"
                        if not limit
                        else ("slide" if abs(fx) >= limit else "creep")
                    )
                else:
                    u = vx + dt * (demand - fx) / (mass + dt * drag)
                    mode = (
                        "free" if not limit else ("roll" if fx == demand else "slide")
                    )
                    angular = u / radius
                contacts.append(
                    Contact(
                        patch,
                        angular,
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
                        reserve,
                    )
                )
        actual = tuple(map(math.fsum, zip(*forces)))
        error = tuple(x - f for x, f in zip(wrench, actual))
        if snapshot:
            if info:
                error = (*error, info.residual)
            if prescribed is not None:
                return Solution(
                    (v, y, r),
                    tuple(contacts),
                    actual,
                    max(map(abs, error)),
                    evaluations,
                    None,
                    None,
                    info,
                )
            if vertical is not None:
                response = vertical.solve(*actual[:2], snapshot=True)
                load_error = max(
                    abs(x - y) for x, y in zip(normals, response.normals, strict=True)
                )
                return Solution(
                    (v, y, r),
                    tuple(contacts),
                    actual,
                    max(*map(abs, error), load_error, response.residual),
                    evaluations,
                    None,
                    response,
                    info,
                )
            assert loads is not None
            # Check load consistency against the final rotated forces too.
            check = distribute(p, *axle_loads(actual[0] / p.mass), actual[1])
            load_error = max(abs(x - y) for x, y in zip(loads.normals, check.normals))
            fl, fr, rl, rr = loads.normals
            moment = (fr - fl) * p.front_track_m / 2 + (rr - rl) * p.rear_track_m / 2
            balance = abs(moment + loads.residual - check.requested)
            return Solution(
                (v, y, r),
                tuple(contacts),
                actual,
                max(*map(abs, error), load_error, balance),
                evaluations,
                loads,
                None,
                info,
            )
        return error

    # MINPACK's progress flag alone can report success on a friction boundary.
    # Retry from the explicit estimate, then fail visibly rather than apply
    # a non-conservative partial update.
    evaluations = 0
    if hold is not None:
        return evaluate((0.0, -p.mass * gy, 0.0), True)
    zero = (0.0, 0.0, 0.0)
    explicit = tuple(-x for x in evaluate(zero))
    for scale in (0.0, 1.0, 0.5, 1.5, -1.0):
        seed = tuple(scale * x for x in explicit)
        result = root(evaluate, seed, options={"maxfev": 100, "xtol": 1e-11})
        evaluations += result.nfev
        answer = evaluate(result.x, True)
        if math.isfinite(answer.residual) and answer.residual <= TOL:
            return answer
    raise ContactConvergenceError(
        f"LOS-590: dt={dt}, wrench residual={answer.residual}"
    )
