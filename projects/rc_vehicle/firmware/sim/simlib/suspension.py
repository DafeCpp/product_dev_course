"""LOS-592. Small-angle heave, roll, pitch and four unsprung masses (SI)."""

import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .sim_params import SimParams

Road = Callable[[float, float, float, int], float]  # world x, y, time, FL..RR
ZERO = (0.0,) * 7


def bump(s: float, height: float = 0.005, length: float = 0.2) -> float:
    """Raised cosine along a track, s measured from the leading edge."""
    return (
        height * 0.5 * (1 - math.cos(math.tau * s / length)) if 0 < s < length else 0.0
    )


@dataclass(frozen=True)
class Motion:
    q: tuple[float, ...] = ZERO
    v: tuple[float, ...] = ZERO
    time: float = 0.0
    airborne: tuple[float, ...] = (0.0,) * 4


@dataclass(frozen=True)
class Response:
    motion: Motion  # end state, forces and accelerations at midpoint
    acceleration: tuple[float, ...]
    normals: tuple[float, ...]
    springs: tuple[float, ...]
    travel: tuple[float, ...]
    road: tuple[float, ...]
    gap: tuple[float, ...]
    residual: float
    iterations: int
    outside: bool
    plane_rates: tuple[float, float] = (0.0, 0.0)
    plane_accel: tuple[float, float] = (0.0, 0.0)


class VerticalError(RuntimeError):
    """Active contact or travel stop failed to converge."""


class Suspension:
    def __init__(self, p: SimParams, gn: float):
        if not p.suspension:
            raise ValueError("Enable suspension first")

        def corners(key):
            return np.repeat([getattr(p, key + "_front"), getattr(p, key + "_rear")], 2)

        self.h = p.com_height_m
        self.x = np.array([p.com_a] * 2 + [-p.com_b] * 2)
        self.y = (
            np.array(
                [p.front_track_m, -p.front_track_m, p.rear_track_m, -p.rear_track_m]
            )
            / 2
        )
        mu = corners("unsprung_mass")
        ms = p.mass - sum(mu)
        self.mass = np.array([ms, p.Ixx_s, p.Iyy_s, *mu])
        # Body attachment heights relative to the sprung CG.
        self.arms = np.column_stack((np.ones(4), self.y, -(self.x + mu @ self.x / ms)))
        self.D = np.column_stack((-self.arms, np.eye(4)))
        self.ks, self.cs, self.kt, self.ct = map(corners, ("ks", "cs", "kt", "ct"))
        self.bump, self.droop = corners("bump"), corners("droop")
        self.n0 = (
            p.mass
            * gn
            * np.array([p.com_b] * 2 + [p.com_a] * 2)
            / (2 * (p.com_a + p.com_b))
        )
        self.s0 = self.n0 - mu * gn
        self.gn0 = gn
        self.K = self.D.T @ (self.ks[:, None] * self.D)
        self.C = self.D.T @ (self.cs[:, None] * self.D)
        self.K[3:, 3:] += np.diag(self.kt)
        self.C[3:, 3:] += np.diag(self.ct)
        self.frequencies = (
            np.sqrt(
                np.linalg.eigvalsh(self.K / np.sqrt(np.outer(self.mass, self.mass)))
            )
            / math.tau
        )
        self.max_dt = min(0.001, 1 / (18 * self.frequencies[-1]))

    def equilibrium(self, fx=0.0, fy=0.0) -> Motion:
        """Preload on a smooth plane, before stops or loss of contact."""
        q = np.linalg.solve(self.K, [0, self.h * fy, -self.h * fx, 0, 0, 0, 0])
        travel = self.D @ q
        if (
            np.any(self.n0 < self.kt * q[3:])
            or np.any(travel > self.bump)
            or np.any(travel < -self.droop)
        ):
            raise ValueError(
                "Static suspension equilibrium outside travel/contact range"
            )
        return Motion(tuple(q))

    def initial(self, m: Motion):
        """Trim reading before the first positive step, on the datum plane."""
        travel = self.D @ m.q
        return Response(
            m,
            ZERO,
            tuple(self.n0 - self.kt * m.q[3:]),
            tuple(self.s0 + self.ks * travel),
            tuple(travel),
            (0.0,) * 4,
            (0.0,) * 4,
            0.0,
            0,
            False,
        )

    def prepare(self, motion: Motion, dt: float, road0, road1, gn: float):
        return Midpoint(self, motion, dt, np.asarray(road0), np.asarray(road1), gn)


class Midpoint:
    """One pure trial map shared by all wrench iterations of a substep.

    q_mid = q0 + h*v0 + h²*a, v_mid = v0 + h*a, h = dt/2.
    Eliminate the linear part once. Rebuild the tangent only for unilateral
    constraints and cubic stops. No clamping of the accepted state.
    """

    def __init__(self, s: Suspension, m: Motion, dt: float, r0, r1, gn):
        self.s, self.m, self.dt = s, m, dt
        self.h = dt / 2
        h = self.h
        self.v = np.array(m.v)
        self.q = np.array(m.q) + h * self.v
        self.road = (r0 + r1) * 0.5
        self.matrix = np.diag(s.mass) + h * s.C + h * h * s.K
        rhs = -s.K @ self.q - s.C @ self.v
        rhs[3:] += s.kt * self.road + s.ct * (r1 - r0) / dt
        self.base = (
            s.n0
            + s.kt * (self.road - self.q[3:])
            + s.ct * ((r1 - r0) / dt - self.v[3:])
        )
        self.weight = s.mass * (s.gn0 - gn)
        self.weight[1:3] = 0
        self.rhs = rhs + self.weight
        loads = np.zeros((7, 3))
        loads[:, 0] = self.rhs
        loads[2, 1] = -s.h
        loads[1, 2] = s.h
        self.coeff = np.linalg.solve(self.matrix, loads)
        self.tangent = h * h * s.kt + h * s.ct

    def solve(self, fx: float, fy: float, snapshot=False):
        s, h = self.s, self.h
        a = self.coeff @ (1.0, fx, fy)
        # Most contact iterations remain on the unconstrained linear branch.
        if not snapshot:
            q = self.q + h * h * a
            travel = s.D @ q
            normal = self.base - self.tangent * a[3:]
            if (
                min(normal) > 0
                and min(s.n0 / s.kt + self.road - q[3:]) > 0
                and min(s.bump - travel) >= 0
                and min(s.droop + travel) >= 0
            ):
                return normal
        rhs = self.rhs.copy()
        rhs[1] += s.h * fy
        rhs[2] -= s.h * fx
        for iteration in range(1, 13):
            q = self.q + h * h * a
            travel = s.D @ q
            excess = np.maximum(travel - s.bump, 0) + np.minimum(travel + s.droop, 0)
            stop = 1e8 * excess**3
            depth = s.n0 / s.kt + self.road - q[3:]
            linear = self.base - self.tangent * a[3:]
            normal = np.where(depth > 0, np.maximum(linear, 0), 0)
            residual = self.matrix @ a - rhs + s.D.T @ stop
            residual[3:] += linear - normal
            error = max(abs(residual))
            if error < 1e-10:
                break
            jac = self.matrix.copy()
            jac[3:, 3:] -= np.diag(self.tangent * (normal == 0))
            jac += s.D.T @ ((3e8 * h * h * excess**2)[:, None] * s.D)
            a -= np.linalg.solve(jac, residual)
        else:
            raise VerticalError(f"Vertical residual {error} at t={self.m.time}")
        if not snapshot:
            return normal
        v = self.v + h * a
        springs = s.s0 + s.ks * travel + s.cs * (s.D @ v) + stop
        air = np.where(normal == 0, np.array(self.m.airborne) + self.dt, 0.0)
        end = Motion(
            tuple(self.q + h * (self.v + self.dt * a)),
            tuple(self.v + self.dt * a),
            self.m.time + self.dt,
            tuple(air),
        )
        outside = max(abs(end.q[1]), abs(end.q[2])) > 0.2 or max(air) > 0.05
        return Response(
            end,
            tuple(a),
            tuple(normal),
            tuple(springs),
            tuple(travel),
            tuple(self.road),
            tuple(np.maximum(-depth, 0)),
            float(error),
            iteration,
            bool(outside),
        )
