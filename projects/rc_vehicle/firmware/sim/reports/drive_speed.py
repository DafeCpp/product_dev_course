"""LOS-596. Fixed 500 Hz estimator inputs, independent rotor and body traces."""

import csv
import io
import subprocess
from collections import Counter
from itertools import groupby
from pathlib import Path

import numpy as np

from simlib import find_sim_host

ROOT = Path(__file__).parent
REASONS = [
    "off",
    "accepted",
    "missing",
    "duplicate",
    "stale",
    "fault",
    "profile",
    "outlier",
    "slip",
    "order",
    "low",
    "acquiring",
    "paused",
]
GRIP = ("load", "climb")
SLIP = ("spin", "lock", "drift", "lift", "check_spin")


def trace(rows):
    end = np.array([0, *[int(r["end_ms"]) for r in rows]])
    time = np.arange(2, end[-1] + 1, 2)

    def channel(key, t):
        return np.interp(t, end, [0, *[float(r[key]) for r in rows]])

    vx = channel("vx", time)
    theta = np.radians(channel("pitch_deg", time))
    ax = np.diff(vx, prepend=0) / 0.002 / 9.80665 - np.sin(theta) + 0.006
    # Every tenth IMU tick starts a request. Alternate 8/10/12 ms round trips.
    request = np.arange(0, len(time) - 6, 10)
    delay = 4 + np.arange(len(request)) % 3
    table = np.zeros((len(time), 10))
    for j, key in ((0, "gas"), (1, "steer"), (4, "yaw_dps")):
        table[:, j] = [float(rows[k][key]) for k in np.searchsorted(end[1:], time)]
    vy = channel("vy", time)
    yaw = np.radians(table[:, 4])
    table[:, 8] = (np.diff(vy, prepend=0) / 0.002 + yaw * vx) / 9.80665
    table[:, 9] = np.degrees(np.diff(theta, prepend=0)) / 0.002
    table[:, 2] = ax - yaw * vy / 9.80665
    table[:, 3] = np.cos(theta)
    table[request + delay, 5] = [
        {"ok": 1, "down": 0, "fault": 2}[rows[k]["link"]]
        for k in np.searchsorted(end[1:], time[request])
    ]
    table[request + delay, 6] = np.round(channel("erpm", time[request]))
    table[request + delay, 7] = delay * 2000
    return vx, table


def replay(host, pairs, table, mode):
    stream = io.StringIO()
    stream.write(f"{mode} {pairs}\n")
    np.savetxt(stream, table, fmt="%.9g")
    output = subprocess.run(
        [host, "--drive-speed-replay"],
        input=stream.getvalue(),
        text=True,
        capture_output=True,
        check=True,
    )
    data = np.loadtxt(io.StringIO(output.stdout))
    assert (
        data.shape == (len(table), 6)
        and np.isfinite(data).all()
        and not data[:, 5].any()
    )
    return data


def compare(host):
    report = []
    grip = []
    check = []
    with (ROOT / "los-596-input.csv").open() as f:
        for case, group in groupby(csv.DictReader(f), key=lambda row: row["case"]):
            rows = list(group)
            vx, table = trace(rows)
            out = [replay(host, rows[0]["pairs"], table, i) for i in range(3)]
            np.testing.assert_array_equal(out[0][:, 0], out[1][:, 0])
            errors = [d[:, 0] - vx for d in out]
            if case in GRIP:
                grip.append(errors)
            if case in ("check_load", "check_hill"):
                check.append(errors)
            for mode, data, error in zip(
                ("off", "shadow", "fused"), out, errors, strict=True
            ):
                counts = Counter(REASONS[int(v)] for v in data[table[:, 5] > 0, 1])
                n = sum(counts.values())
                recovery = ""
                if mode == "fused" and case == "loss":
                    resumed = np.flatnonzero(data[1500:, 2] == 2)
                    recovery = int(resumed[0] * 2 + 2) if len(resumed) else "none"
                # Delay at the first positive crossing of 50% peak speed.
                lag = ""
                if vx.max() > 0:
                    target = vx.max() / 2
                    crossings = np.flatnonzero(data[:, 0] >= target)
                    lag = (
                        int(2 * (crossings[0] - np.argmax(vx >= target)))
                        if len(crossings)
                        else "none"
                    )
                report.append(
                    {
                        "case": case,
                        "mode": mode,
                        "rmse": np.sqrt(np.mean(error**2)),
                        "bias": np.mean(error),
                        "p95": np.percentile(abs(error), 95),
                        "peak": max(abs(error)),
                        "lag_ms": lag,
                        "recovery_ms": recovery,
                        "frames": n,
                        "fractions": " ".join(
                            f"{k}={v / n:.4f}" for k, v in sorted(counts.items())
                        ),
                    }
                )
    return report, [
        np.sqrt(np.mean(np.hstack(group) ** 2, axis=1)) for group in (grip, check)
    ]


if __name__ == "__main__":
    report, (rmse, check) = compare(find_sim_host())
    with (ROOT / "los-596.csv").open("w") as f:
        writer = csv.DictWriter(f, fieldnames=report[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(report)
    print("RMSE off/shadow/fused", rmse)
    print("Check RMSE off/shadow/fused", check)
    for r in report:
        if r["mode"] != "shadow":
            print(
                r["case"],
                r["mode"],
                *(round(r[k], 3) for k in ("rmse", "p95", "peak")),
                r["fractions"],
                r["recovery_ms"],
            )
