"""Estimate drive speed residuals on a straight shadow run with external vx."""

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np


def residuals(log, reference, delay_ms):
    """One row per distinct reply. Never select by EKF innovation or acceptance."""
    ref = np.array([(float(r["ts_ms"]), float(r["vx_ref"])) for r in reference])
    if (
        len(ref) < 2
        or not np.isfinite(ref).all()
        or not np.all(np.diff(ref[:, 0]) > 0)
        or not np.isfinite(delay_ms)
        or delay_ms < 0
    ):
        raise ValueError("Check timestamps, reference speed and delay")
    seen = set()
    groups = defaultdict(list)
    for row in log:
        if int(row["speed_mode"]) != 1:
            raise ValueError("Expected a single v3 shadow run")
        if not int(row["esc_valid"]) or int(row["esc_fault"]):
            continue
        reason = int(row["speed_reason"])
        if reason == 6:
            raise ValueError("Missing drive calibration")
        if reason not in (1, 7, 8, 10, 11) or float(row["speed_R"]) <= 0:
            continue
        rx = int(row["esc_rx_ms"])
        key = (rx, int(row["esc_seq"]))
        if key in seen:
            continue
        seen.add(key)
        t = rx - delay_ms
        if not ref[0, 0] <= t <= ref[-1, 0]:
            continue
        i = np.searchsorted(ref[:, 0], t)
        if ref[i, 0] != t and ref[i, 0] - ref[i - 1, 0] > 100:
            continue  # do not interpolate through video outages
        rpm, v = float(row["esc_erpm"]), float(row["v_drive"])
        if not np.isfinite([rpm, v]).all():
            raise ValueError("Non-finite rotor data")
        band = int(abs(rpm) // 1000) * 1000
        error = v - np.interp(t, ref[:, 0], ref[:, 1])
        groups[(int(np.sign(v)), band)].append(error)
    if not groups:
        raise ValueError("No matching shadow frames")
    for (direction, band), err in sorted(groups.items()):
        yield (
            direction,
            band,
            len(err),
            np.mean(err),
            np.std(err, ddof=1) if len(err) > 1 else "",
            np.percentile(np.abs(err), 95),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shadow", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--delay-ms", required=True, type=float)
    args = parser.parse_args()
    try:
        with args.shadow.open() as log, args.reference.open() as ref:
            rows = list(
                residuals(csv.DictReader(log), csv.DictReader(ref), args.delay_ms)
            )
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["direction", "abs_erpm_from", "n", "bias", "sigma", "p95"])
    writer.writerows(rows)
