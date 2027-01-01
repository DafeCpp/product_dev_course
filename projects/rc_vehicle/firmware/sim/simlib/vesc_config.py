"""LOS-584. Отдельный профиль СИ, вне числовых полей подгонки SimParams."""

import json
import math
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path


@dataclass(frozen=True)
class VescConfig:
    gear_ratio: float  # ω двигателя / ω колёс
    source: str = "bench"
    pole_pairs: int = 2
    resistance_ohm: float = 0.031198
    inductance_h: float = 8.499e-6
    flux_wb: float = 0.0009708
    drive_a: float = 10.0
    brake_a: float = 5.0
    drive_scale: float = 0.0
    brake_scale: float = 0.0
    discharge_a: float = 5.0
    charge_a: float = 0.0  # модуль разрешённого тока заряда
    cut_start_v: float = 10.5
    cut_end_v: float = 9.9
    regen_start_v: float = 12.3
    regen_end_v: float = 12.6
    max_erpm: float = 50000.0
    erpm_start: float = 0.8
    bench_timeout_ms: int = 1000
    bench_timeout_brake_a: float = 0.0

    # Допущения SIL, в том числе неизвестная конфигурация PPM.
    efficiency: float = 0.9
    voc_v: float = 11.5
    battery_ohm: float = 0.05
    modulation: float = 0.95
    power_w: float = 100.0
    damping_ns_m: float = 0.6
    wheels_up: bool = False
    min_us: int = 1000
    neutral_us: int = 1500
    max_us: int = 2000
    reversed: bool = False
    deadband: float = 0.0
    ppm_mode: str = "CURRENT_BRAKE_REV_HYST"
    ppm_start_us: int = 1000
    ppm_center_us: int = 1500
    ppm_end_us: int = 2000
    hyst: float = 0.05
    curve: float = 0.0
    brake_curve: float = 0.0
    ramp_pos_s: float = 0.2
    ramp_neg_s: float = 0.1
    safe_start: bool = True
    direction_erpm: float = 2500.0
    ppm_timeout_ms: int = 200
    ppm_timeout_brake_a: float = 0.0

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if field.type is float:
                if type(value) not in (int, float) or not math.isfinite(value):
                    raise ValueError(field.name)
                if value < 0 and field.name not in ("curve", "brake_curve"):
                    raise ValueError(field.name)
            elif type(value) is not field.type:
                raise ValueError(field.name)
        if self.ppm_mode not in ("CURRENT_BRAKE_REV_HYST", "CURRENT", "CURRENT_NOREV_BRAKE"):
            raise ValueError("ppm_mode")
        if self.source not in ("bench", "vesc_pwm"):
            raise ValueError("source")
        if min(self.gear_ratio, self.pole_pairs, self.resistance_ohm, self.inductance_h,
               self.flux_wb, self.voc_v, self.max_erpm, self.direction_erpm,
               self.bench_timeout_ms, self.ppm_timeout_ms) <= 0:
            raise ValueError("Положительные параметры двигателя, передачи и таймаута обязательны")
        if not (0 < self.efficiency <= 1 and 0 < self.modulation <= 1
                and max(self.drive_scale, self.brake_scale) <= 1 and self.erpm_start < 1):
            raise ValueError("КПД, модуляция или масштаб вне диапазона")
        if not 0 < self.cut_end_v < self.cut_start_v < self.regen_start_v < self.regen_end_v:
            raise ValueError("Порядок порогов батареи")
        for low, center, high in ((self.min_us, self.neutral_us, self.max_us),
                                  (self.ppm_start_us, self.ppm_center_us, self.ppm_end_us)):
            if not (500 <= low <= center - 100 and center + 100 <= high <= 2500):
                raise ValueError("Диапазон импульсов в мкс")
        if (self.hyst >= 1 or self.deadband > 0.5
                or max(abs(self.curve), abs(self.brake_curve)) > 1):
            raise ValueError("Настройки входа PPM")

    def save(self, path: str | Path) -> None:
        data = {"schema": "vesc-si-1", "params": asdict(self)}
        Path(path).write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "VescConfig":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if (not isinstance(data, dict) or set(data) != {"schema", "params"}
                or data["schema"] != "vesc-si-1" or not isinstance(data["params"], dict)
                or set(data["params"]) != {f.name for f in fields(cls)}):
            raise ValueError("Требуется полный профиль vesc-si-1")
        return cls(**data["params"])


HIMOTO_SAVED = VescConfig(gear_ratio=18.0)
HIMOTO_SIL = replace(HIMOTO_SAVED, source="vesc_pwm", drive_scale=1.0, brake_scale=1.0)


def hsp_bench(gear_ratio: float) -> VescConfig:
    """Synthetic 2S current bench only, no hardware settings."""
    return VescConfig(
        gear_ratio=gear_ratio, pole_pairs=1, resistance_ohm=0.06,
        inductance_h=25e-6, flux_wb=0.0029, drive_a=6, brake_a=3,
        discharge_a=4, charge_a=0, voc_v=7.6, cut_start_v=7, cut_end_v=6.6,
        regen_start_v=8.1, regen_end_v=8.4, max_erpm=18000,
        battery_ohm=0.04, power_w=30, drive_scale=1, brake_scale=1,
        source="vesc_pwm", efficiency=1, damping_ns_m=0,
    )
