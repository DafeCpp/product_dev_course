"""LOS-591. Quasi-static roll balance, SI units, FL FR RL RR."""

import math
from dataclasses import dataclass

from .sim_params import SimParams

# Numerical tolerances for classification, not a physical lift threshold.
LOAD_EPS = 1e-10  # N
MOMENT_EPS = 1e-10  # N m


@dataclass(frozen=True)
class LoadTransfer:
    fy: float
    nf: float
    nr: float
    normals: tuple[float, float, float, float]
    requested: float
    front: float
    rear: float
    residual: float
    capacity: float

    @property
    def unloaded(self) -> tuple[bool, ...]:
        return tuple(n <= LOAD_EPS for n in self.normals)

    @property
    def at_limit(self) -> bool:
        return abs(self.requested) >= self.capacity - MOMENT_EPS

    @property
    def outside(self) -> bool:
        return abs(self.residual) > MOMENT_EPS

    @property
    def ltr(self) -> tuple[float | None, float | None, float | None]:
        """Signed right-minus-left fraction on front, rear and entire vehicle."""
        fl, fr, rl, rr = self.normals
        return (
            (fr - fl) / self.nf if self.nf else None,
            (rr - rl) / self.nr if self.nr else None,
            ((fr - fl) + (rr - rl)) / (self.nf + self.nr)
            if self.nf + self.nr
            else None,
        )


def _pair(total: float, track: float, moment: float) -> tuple[float, float]:
    # Compute the lighter side first. Subtraction preserves the axle sum
    # and makes a saturated contact exactly force-free, even for unlimited μ.
    light = max(0.0, total / 2 - abs(moment) / track)
    if light <= min(LOAD_EPS, total / 2) and moment:
        light = 0.0
    heavy = total - light
    return (light, heavy) if moment >= 0 else (heavy, light)


def distribute(p: SimParams, nf: float, nr: float, fy: float) -> LoadTransfer:
    """Split already pitch-limited axle loads using body-frame contact Fy."""
    tf, tr = p.front_track_m, p.rear_track_m
    if not (
        0 <= nf < math.inf
        and 0 <= nr < math.inf
        and math.isfinite(fy)
        and 0 < tf < math.inf
        and 0 < tr < math.inf
    ):
        raise ValueError("Invalid normal loads, tracks or contact force")
    cf, cr = nf * tf / 2, nr * tr / 2
    capacity = cf + cr
    requested = p.com_height_m * fy if p.lateral_load_transfer else 0.0
    # Work in magnitudes: at most cr can be left to the rear axle.
    magnitude = min(abs(requested), capacity)
    front = min(cf, max(magnitude - cr, p.lateral_moment_front_share * magnitude))
    rear = min(cr, magnitude - front)
    if magnitude == capacity:
        front, rear = cf, cr
    mf, mr = math.copysign(front, requested), math.copysign(rear, requested)
    residual = requested - math.copysign(magnitude, requested)
    return LoadTransfer(
        fy,
        nf,
        nr,
        (*_pair(nf, tf, mf), *_pair(nr, tr, mr)),
        requested,
        mf,
        mr,
        residual,
        capacity,
    )
