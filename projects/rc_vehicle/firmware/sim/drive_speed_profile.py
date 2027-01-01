"""Generate the board-specific LOS-596 header from LOS-594 observations only."""

import argparse
import re
from pathlib import Path

from simlib.passports import digest, load, validate

PAIRS = {"himoto_sct16": 2, "hsp_flying_fish_1": 1}


def header(doc: dict, mode: str, sign: int, evidence: str) -> str:
    records = validate(doc)
    vehicle = doc["vehicle_id"]
    revision = doc["revision"]
    if mode not in ("shadow", "fused") or vehicle not in PAIRS or sign not in (-1, 1):
        raise ValueError("Неизвестный режим, машина или знак")
    for identifier in (revision, evidence):
        if not re.fullmatch(r"[a-zA-Z0-9._/-]{1,96}", identifier):
            raise ValueError("Нужны идентификаторы ревизии и протокола проверки")
    pairs = records["pole_pairs"]["value"]
    if pairs != PAIRS[vehicle]:
        raise ValueError("Сверьте число пар полюсов")
    ratio = records.get("gear_ratio", {}).get("value", 0)
    radius = records.get("wheel_radius_m", {}).get("value", 0)
    if mode == "fused":
        for part in ("motor", "esc", "pinion", "wheels"):
            if doc["components"][part]["state"] not in ("installed", "calibrated"):
                raise ValueError(f"{part}: узел не установлен")
        for field in ("gear_ratio", "wheel_radius_m", "pole_pairs"):
            if records.get(field, {}).get("status") != "measured":
                raise ValueError(f"{field}: нет измерения этой ревизии")
        if not 1 <= ratio <= 100 or not 0.005 <= radius <= 0.2:
            raise ValueError("G или R вне диапазона")
    # No experimental overrides, legacy VESC fields or assumed pinion.
    confirmed = "true" if mode == "fused" else "false"
    return f'''#pragma once
#include "drive_speed.hpp"

// rc-passport-1 SHA256 {digest(doc)}
namespace rc_vehicle {{
inline constexpr DriveSpeedProfile kDriveSpeedProfile{{
    1, true, SpeedMode::{mode.title()}, "{vehicle}", "{revision}",
    "{evidence}", {pairs}, {float(ratio)}f, {float(radius)}f, {sign}, {confirmed}}};
}}  // namespace rc_vehicle
'''


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("passport")
    parser.add_argument("--sign", type=int, choices=[-1, 1], required=True)
    parser.add_argument("--mode", choices=["shadow", "fused"], default="shadow")
    parser.add_argument(
        "--evidence", required=True, help="ID протокола знака и проверки"
    )
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = header(load(args.passport), args.mode, args.sign, args.evidence)
        with args.out.open("x") as f:
            f.write(result)
    except (OSError, ValueError, KeyError) as exc:
        parser.error(str(exc))
