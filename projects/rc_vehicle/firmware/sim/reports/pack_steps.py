"""Estimate effective series resistance from synchronized settled plateaus."""

import argparse
import csv
import itertools
import math
from collections import defaultdict
from pathlib import Path
from statistics import median


def resistance(rows):
    """Samples are external pack current and ESC voltage on a common time base."""
    steps = defaultdict(lambda: defaultdict(list))
    for row in rows:
        phase = row["phase"]
        if phase not in ("before", "after") or int(row["valid"]) != 1:
            continue
        sample = tuple(
            float(row[k]) for k in ("ts_ms", "soc_ref", "pack_a", "esc_v_in")
        )
        _t, z, a, v = sample
        if (
            all(map(math.isfinite, sample))
            and 0 <= z <= 1
            and 0 < v <= 60
            and abs(a) <= 200
        ):
            steps[row["step"]][phase].append(sample)

    estimates = []
    for phases in steps.values():
        before, after = phases["before"], phases["after"]
        if min(len(before), len(after)) < 5:
            continue
        if not 0 < after[0][0] - before[-1][0] <= 500:
            continue
        if after[-1][0] - before[0][0] > 3000:
            continue
        if any(
            not 0 < b[0] - a[0] <= 50
            for samples in (before, after)
            for a, b in itertools.pairwise(samples)
        ):
            continue
        stats = []
        for samples in (before, after):
            z, a, v = (median(s[i] for s in samples) for i in (1, 2, 3))
            if (
                median(abs(s[2] - a) for s in samples) > 0.1
                or median(abs(s[3] - v) for s in samples) > 0.05
            ):
                break
            stats.append((z, a, v))
        if len(stats) != 2:
            continue
        (z0, a0, v0), (z1, a1, v1) = stats
        if abs(z1 - z0) > 0.005 or abs(a1 - a0) < 2:
            continue
        ohm = -(v1 - v0) / (a1 - a0)
        if 0 < ohm < 2:
            estimates.append(ohm)
    if not estimates:
        raise ValueError("No stable current steps")
    return median(estimates), len(estimates)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    args = parser.parse_args()
    with args.csv.open() as f:
        result, n = resistance(csv.DictReader(f))
    print(f"{result:.5f} ohm ({n} steps)")
