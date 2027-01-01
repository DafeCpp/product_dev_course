"""LOS-598. Replay binary frames, audit each trip independently and plot."""

import argparse
import csv
import io
import math
import runpy
import subprocess
from collections import defaultdict
from pathlib import Path

from simlib import find_sim_host
from simlib.battery import Battery
from simlib.vesc_config import HIMOTO_SIL as CONFIG

ROOT = Path(__file__).parent
KEYS = ("out_ah", "in_ah", "out_wh", "in_wh")


def received():
    """20 ms poll, quantized U/I, delayed responses. No SOC on the wire."""
    pack = Battery(3, 0.8, ((0, 9.9), (0.5, 11.5), (1, 12.6)))
    for i in range(401):
        a = (0, 5, 5, 0.15, -2, 0, 3, 0, 0)[i // 50]
        if 300 <= i < 350:
            a = 1.2 if i % 2 else 4.8
        u = pack.parameters(CONFIG).voc_v - a * CONFIG.battery_ohm
        if i:
            pack = pack.advance(a, 0.02)
        if 115 <= i <= 120:
            continue
        yield (
            1000000 + 20000 * i + 8000 + (i % 3) * 1000,
            i + 1,
            1,
            round(u, 1),
            round(a, 2),
        )


def frames(host, samples):
    udp = runpy.run_path(str(ROOT.parents[2] / "tools" / "udp_telem.py"))
    size = udp["FRAME_SIZE"]
    payload = "".join(" ".join(map(str, row)) + "\n" for row in samples)
    data = subprocess.run(
        [host, "--energy-replay"],
        input=payload.encode(),
        capture_output=True,
        check=True,
    ).stdout
    if len(data) % size:
        raise ValueError("Incorrect frame length")
    for start in range(0, len(data), size):
        values = udp["decode_frame"](data[start : start + size])
        yield dict(zip(udp["FIELD_NAMES"], values, strict=True))


def audit(rows):
    """Use only received U/I and timestamps. Compare with recorded end minus start."""
    totals = defaultdict(lambda: [0.0] * 4)
    first, last = {}, {}
    for r in rows:
        if int(r["energy_version"]) != 1:
            raise ValueError("Unsupported energy log")
        if not int(r["esc_valid"]) or not int(r["energy_flags"]) & 1:
            continue
        key = tuple(
            int(r[k])
            for k in ("energy_boot", "energy_trip", "pack_id", "pack_revision")
        )
        t = (int(r["esc_rx_us_hi"]) << 32) + int(r["esc_rx_us_lo"])
        seq = int(r["esc_seq"])
        seg = (int(r["esc_session"]), int(r["energy_segment"]))
        if key in last:
            old, number, segment, _ = last[key]
            if t <= old:
                continue
            if seg == segment:
                if ((seq - number) & 0xFFFFFFFF) != 1 or t - old > 40000:
                    raise ValueError("Incomplete CSV within segment")
                a = float(r["esc_i_in"])
                v = float(r["esc_v_in"])
                if not math.isfinite(a * v):
                    raise ValueError("Invalid input")
                q = abs(a) * (t - old) / 3.6e9
                totals[key][int(a < 0)] += q
                totals[key][2 + int(a < 0)] += q * v
        first.setdefault(key, r)
        last[key] = (t, seq, seg, r)
    if not last:
        raise ValueError("No valid energy frames")
    for key, (_, _, _, end) in last.items():
        for field, total in zip(KEYS, totals[key], strict=True):
            esp = float(end[field]) - float(first[key][field])
            diff = abs(total - esp)
            yield (
                *key,
                field,
                total,
                esp,
                diff,
                100 * diff / total if total >= 1e-6 else "",
            )


def plot(rows):
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(5, 1, sharex=True, figsize=(9, 7), layout="constrained")
    fig.suptitle("LOS-598   /   Синтетическая поездка · вход ESC")
    t = [(int(r["ts_ms"]) - int(rows[0]["ts_ms"])) / 1000 for r in rows]
    channels = [
        ("esc_v_in", "Вход, В"),
        ("esc_i_in", "Ток, А"),
        ("esc_w", "Мощность, Вт"),
        ("pack_soc", "SOC, %"),
        ("net", "Баланс, мВт·ч"),
    ]
    for ax, (field, title) in zip(axes, channels, strict=True):
        y = [
            1000 * (r["out_wh"] - r["in_wh"])
            if field == "net"
            else r[field] * (100 if field == "pack_soc" else 1)
            for r in rows
        ]
        for j in range(1, len(rows)):
            if rows[j]["energy_segment"] != rows[j - 1]["energy_segment"]:
                ax.axvspan(t[j - 1], t[j], color="#f4b65d", alpha=0.4)
                y[j] = math.nan
        ax.plot(t, y, color="#11665f", lw=1.5)
        ax.set_ylabel(title)
        ax.grid(alpha=0.22)
        ax.ticklabel_format(useOffset=False)
    axes[-1].set_xlabel("Время, с   ·   оранжевый интервал исключён из интеграла")
    fig.savefig(ROOT / "los-598.png", dpi=140)


def example():
    host = find_sim_host()
    if not host:
        raise RuntimeError("Set SIM_HOST_BIN")
    rows = list(frames(host, received()))
    fields = [
        "ts_ms",
        "esc_seq",
        "esc_session",
        "esc_rx_us_lo",
        "esc_rx_us_hi",
        "esc_valid",
        "esc_v_in",
        "esc_i_in",
        "esc_w",
        "energy_boot",
        "energy_trip",
        "pack_id",
        "pack_revision",
        "pack_origin",
        "pack_calibrated",
        "soc_source",
        "energy_segment",
        "energy_version",
        "energy_quality",
        "energy_flags",
        "energy_reason",
        "pack_soc",
        "covered_s",
        "missing_s",
    ] + list(KEYS)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fields, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
        writer.writerow(dict(row, ts_ms=row["ts_ms"] + 10))
    (ROOT / "los-598.csv").write_text(buf.getvalue())
    plot(rows)
    return list(audit(csv.DictReader(io.StringIO(buf.getvalue()))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, nargs="?")
    parser.add_argument(
        "--verified-metres",
        type=float,
        help="Independent distance over the exact logged interval",
    )
    args = parser.parse_args()
    if args.csv:
        with args.csv.open() as f:
            rows = list(csv.DictReader(f))
            results = list(audit(rows))
    else:
        results = example()
    for result in results:
        print(*result)
    if args.verified_metres is not None:
        if (
            not args.csv
            or not math.isfinite(args.verified_metres)
            or args.verified_metres < 100
            or len(results) != 4
            or any(
                int(r["energy_flags"]) & 128 or not int(r["energy_flags"]) & 1
                for r in rows
            )
        ):
            parser.error(
                "Need a single continuous log and at least 100 m of independent distance"
            )
        print(
            "ESC Wh/km", 1000 * (results[2][5] - results[3][5]) / args.verified_metres
        )
