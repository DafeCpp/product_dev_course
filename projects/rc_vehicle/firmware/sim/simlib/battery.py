"""LOS-598. Independent pack state for the optional dynamic VESC plant."""

import math
from dataclasses import dataclass, replace

from .vesc_config import VescConfig


@dataclass(frozen=True)
class Battery:
    usable_ah: float
    soc: float
    ocv: tuple[tuple[float, float], ...]
    eta: float = 1.0

    def __post_init__(self):
        if not (
            math.isfinite(self.usable_ah)
            and self.usable_ah > 0
            and 0 <= self.soc <= 1
            and 0 < self.eta <= 1
        ):
            raise ValueError("Invalid capacity, SOC or charge efficiency")
        if not self.ocv or self.ocv[0][0] != 0 or self.ocv[-1][0] != 1:
            raise ValueError("OCV must span usable SOC")
        for i, (z, v) in enumerate(self.ocv):
            if not (0 <= z <= 1 and math.isfinite(v) and v > 0) or (
                i and (z <= self.ocv[i - 1][0] or v < self.ocv[i - 1][1])
            ):
                raise ValueError("Invalid OCV curve")

    def parameters(self, config: VescConfig) -> VescConfig:
        # The FOC bus solver already accounts for battery_ohm and all cutoffs.
        for (lo, a), (hi, b) in zip(self.ocv, self.ocv[1:], strict=False):
            if self.soc <= hi:
                return replace(
                    config,
                    voc_v=a + (b - a) * (self.soc - lo) / (hi - lo),
                    charge_a=config.charge_a if self.soc < 1 else 0.0,
                    discharge_a=config.discharge_a if self.soc > 0 else 0.0,
                )
        raise ValueError("SOC outside curve")

    def advance(self, current: float, seconds: float) -> "Battery":
        if not (math.isfinite(current) and math.isfinite(seconds) and seconds >= 0):
            raise ValueError("Invalid interval")
        used = (
            current
            * seconds
            * (self.eta if current < 0 else 1)
            / (3600 * self.usable_ah)
        )
        return replace(self, soc=max(0.0, min(1.0, self.soc - used)))
