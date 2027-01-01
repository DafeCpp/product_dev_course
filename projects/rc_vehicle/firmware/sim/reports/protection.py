"""LOS-599. Control ticks at 500 Hz and held VESC replies at 50 Hz."""

import csv
import math
import runpy
import subprocess
from dataclasses import replace
from pathlib import Path

from simlib import find_sim_host
from simlib.battery import Battery
from simlib.vesc import VescDrive
from simlib.vesc_config import HIMOTO_SIL

HERE = Path(__file__).parent
UDP = runpy.run_path(str(HERE.parents[2] / "tools" / "udp_telem.py"))
CASES = (
    "heat",
    "sag",
    "brief",
    "overload",
    "stall",
    "early",
    "reverse",
    "loss",
    "fault",
    "combined",
    "charge",
    "overvoltage",
    "vesc",
)
KEYS = (
    "ts_ms",
    "esc_valid",
    "guard_sequence",
    "esc_v_in",
    "esc_t_fet",
    "esc_i_in",
    "esc_i_motor",
    "esc_erpm",
    "guard_state",
    "guard_reasons",
    "guard_first",
    "guard_age",
    "guard_forward",
    "guard_before",
    "guard_after",
    "guard_pulse",
    "guard_fault",
)


def samples(case):
    if case == "vesc":
        drive = VescDrive(
            replace(HIMOTO_SIL, source="bench"),
            Battery(3, 0.5, ((0, 9.9), (0.5, 11.5), (1, 12.6))),
        )
    if case == "reverse":
        # Place each recorded USB observation on the next 2 ms control tick.
        with (HERE.parents[2] / "docs/media/himoto/speed.csv").open() as src:
            trace = {
                320 + 2 * math.ceil(float(r["ms_from_command"]) / 2): r
                for r in csv.DictReader(src)
            }
    for t in range(0, 2400, 2):
        new = t % 20 == 0
        request = (
            0.9
            if 320 <= t < 900
            or t >= 2100
            or case in ("loss", "fault", "combined", "reverse")
            and t >= 320
            else 0
        )
        link = True
        v, amps, motor, rpm, fet, fault = 12.0, 1.0, 2.0, 0, 34.0, 0
        if case == "vesc":
            drive.command(4 if request else 0)
            drive.step(0.002, 0, 45, 0.03)
            if new:
                raw = drive.read_values()
                v, amps, motor, rpm = (
                    raw["voltage_dv"] / 10,
                    raw["input_ca"] / 100,
                    raw["motor_ca"] / 100,
                    raw["erpm"],
                )
        if 400 <= t < 800:
            if case in ("heat", "combined"):
                fet = min(76, 60 + (t - 400) / 15)
            if case in ("sag", "combined") or case == "brief" and t < 440:
                v = 10.44
            if case == "overload":
                amps = 6
            if case == "stall":
                motor = 7

            if case == "fault":
                fault = 249
            if case == "charge":
                amps = -0.1
            if case == "overvoltage":
                v, request = 12.7, -0.5
        if case == "early" and t == 340:
            rpm = -498
        if case == "reverse" and t > 320:
            new = t in trace
            if new:
                r = trace[t]
                rpm = int(r["erpm"])
                v = int(r["decivolt"]) / 10
                amps = int(r["battery_cA"]) / 100
                motor = int(r["motor_cA"]) / 100
                fet = int(r["fet_decicelsius"]) / 10
                fault = int(r["fault"])
        if case in ("loss", "combined", "fault") and 600 <= t < 1000:
            new = False
            if case == "combined":
                link = False
        yield [
            int(new),
            request,
            int(link),
            int(t == 280),
            v,
            amps,
            motor,
            rpm,
            fet,
            fault,
        ]


def replay(host, case):
    data = "".join(" ".join(map(str, row)) + "\n" for row in samples(case))
    blob = subprocess.run(
        [host, "--protection-replay"],
        input=data.encode(),
        capture_output=True,
        check=True,
    ).stdout
    size = UDP["FRAME_SIZE"]
    assert len(blob) == 1200 * size
    for start in range(0, len(blob), size):
        row = dict(
            zip(
                UDP["FIELD_NAMES"],
                UDP["decode_frame"](blob[start : start + size]),
                strict=True,
            )
        )
        if not row["esc_valid"]:
            for key in ("esc_v_in", "esc_t_fet", "esc_i_in", "esc_i_motor", "esc_erpm"):
                row[key] = None
        yield {key: row[key] for key in KEYS}


def report():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(3, 2, figsize=(11, 8), layout="constrained", sharex=True)
    titles = {
        "heat": "Нагрев и охлаждение",
        "sag": "Длительная просадка",
        "loss": "Потеря UART при полном газе",
        "stall": "Заклинивание",
        "early": "Один отрицательный отсчёт",
        "reverse": "Лог Himoto · −655 eRPM",
    }
    with (HERE / "los-599.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=("case", *KEYS), lineterminator="\n")
        writer.writeheader()
        for case in CASES:
            rows = list(replay(find_sim_host(), case))
            for i, row in enumerate(rows):
                if (
                    i % 10
                    and row["guard_sequence"] == rows[i - 1]["guard_sequence"]
                    and row["guard_state"] == rows[i - 1]["guard_state"]
                ):
                    continue
                writer.writerow(
                    dict(
                        case=case,
                        **{
                            k: format(v, ".6g") if isinstance(v, float) else v
                            for k, v in row.items()
                        },
                    )
                )
            if case in titles:
                ax = axes.flat[list(titles).index(case)]
                for key, label in (
                    ("guard_forward", "Предел"),
                    ("guard_before", "Запрос"),
                    ("guard_after", "Выход"),
                ):
                    ax.step(
                        [r["ts_ms"] for r in rows],
                        [r[key] for r in rows],
                        where="post",
                        label=label,
                    )
                ax.set_title(titles[case], loc="left")
                ax.grid(alpha=0.2)
                ax.set_ylim(-0.05, 1.15)
    for ax in axes[-1]:
        ax.set_xlabel("Время, мс")
    for ax in axes[:, 0]:
        ax.set_ylabel("Доля команды")
    axes[0, 0].legend(ncol=3, fontsize=8)
    fig.suptitle("Защита привода · синтетический профиль 59901")
    fig.savefig(HERE / "los-599.png", dpi=130)


if __name__ == "__main__":
    report()
