"""LOS-602. Подготовка и офлайн-проверка прямолинейных заездов с RC-пультом."""

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.signal import savgol_filter

from simlib import VehicleModel, get_profile

FIELDS = ("ts_ms", "rc_throttle", "rc_steering", "throttle", "steering",
          "cmd_throttle", "cmd_steering", "ax", "ay", "az", "gx", "gy", "gz", "rc_ok", "failsafe_active")
MODES = ("coast", "brake")


def prepare(root, low, high):
    if not (np.isfinite([low, high]).all() and 0 < low < high and low*1.1 < high*0.9):
        raise ValueError("Нужны две положительные скорости с непересекающимися окнами ±10%")
    root.mkdir(parents=True, exist_ok=False)
    with (root / "plan.csv").open("w", newline="", encoding="utf-8") as file:
        plan = csv.writer(file)
        plan.writerow(["run", "target_mps", "mode", "battery_V", "notes"])
        for level, target in (("low", low), ("high", high)):
            for repeat in range(1, 4):
                for mode in MODES if repeat % 2 else reversed(MODES):
                    name = f"{level}-{mode}-{repeat}"
                    plan.writerow([name, target, mode, "", ""])
                    folder = root / name
                    folder.mkdir()
                    config = dict(target_mps=target, mode=mode, command_ms=None,
                                  video_sync_ms=[None, None], log_sync_ms=[None, None],
                                  stop_mps=None, esc_evidence="", straight_verified=False)
                    (folder / "run.json").write_text(json.dumps(config, indent=2) + "\n")
                    (folder / "track.csv").write_text("video_ms,x_m\n")
    (root / "session.txt").write_text(
        "Дата, место, оператор, покрытие, уклон, погода:\n"
        "Машина, масса, шины, батарея, FW, режим, стабилизация:\n"
        "ESC, прошивка, режим нейтрали/тормоза/реверса, пороги, проверка failsafe:\n"
        "Камера, калибровка, смещение ЦМ, частота, ошибка координат и скорости:\n"
        "События синхронизации, задержки, IMU (оси, единицы, частота), лог ESC:\n"
        "Пилотные прогоны, выбор скоростей и порога остановки, зона выбега:\n",
        encoding="utf-8")


def read_table(path, fields):
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = csv.DictReader(file)
        if any((rows.fieldnames or []).count(k) != 1 for k in fields):
            raise ValueError(f"{path.name}: проверьте заголовок {fields}")
        data = np.array([[float(row[k]) for k in fields] for row in rows])
    if len(data) < 2 or not np.isfinite(data).all() or np.any(np.diff(data[:, 0]) <= 0):
        raise ValueError(f"{path.name}: нужны конечные значения и растущее время")
    return dict(zip(fields, data.T))


def anchors(values, time):
    a = np.asarray(values, dtype=float)
    if a.shape != (2,) or not time[0] <= a[0] < a[1] <= time[-1]:
        raise ValueError("Две метки синхронизации должны лежать внутри записи")
    return a


def first_held(mask, count, reason):
    hits = np.flatnonzero(np.convolve(mask.astype(int), np.ones(count), "valid") == count)
    if not len(hits):
        raise ValueError(reason)
    return int(hits[0])


def measure(folder):
    cfg = json.loads((folder / "run.json").read_text())
    mode = cfg["mode"]
    if (mode not in MODES or not isinstance(cfg["esc_evidence"], str)
            or not cfg["esc_evidence"].strip() or cfg["straight_verified"] is not True):
        raise ValueError("Подтвердите режим ESC и прямолинейность по видео")
    target, threshold, command = (float(cfg[k]) for k in ("target_mps", "stop_mps", "command_ms"))
    if not np.isfinite([target, threshold, command]).all() or not 0 < threshold < target*.2:
        raise ValueError("Проверьте скорость, порог остановки и время команды")
    log = read_table(folder / "telemetry.csv", FIELDS)
    track = read_table(folder / "track.csv", ("video_ms", "x_m"))
    ts = log["ts_ms"]
    v = anchors(cfg["video_sync_ms"], track["video_ms"])
    t = anchors(cfg["log_sync_ms"], ts)
    scale = (t[1]-t[0]) / (v[1]-v[0])
    video = t[0] + (track["video_ms"]-v[0])*scale
    if abs(scale-1) > .01 or np.diff(video).max() > 25 or np.diff(ts).max() > 25:
        raise ValueError("Дрейф >1% или разрыв данных >25 мс")
    if not (t[0]+500 <= command <= t[1]-500) or command not in ts:
        raise ValueError("Выберите строку команды внутри синхронного интервала с запасом 500 мс")
    if any(np.max(abs(log[k])) > 1 for k in FIELDS[1:7]):
        raise ValueError("Команды вне диапазона ±1")

    # Общая сетка 100 Гц с центром на команде. С каждой стороны фильтра
    # оставляем по четыре точки, чтобы не использовать краевые оценки.
    grid = command + np.arange(-440, t[1]-command, 10.)
    driving = (ts >= t[0]) & (ts <= t[1])
    if np.any(log["rc_ok"][driving] != 1) or np.any(log["failsafe_active"][driving] != 0):
        raise ValueError("Потеря RC или failsafe")
    x = np.interp(grid, video, track["x_m"])
    speed, accel = (savgol_filter(x, 9, 2, deriv=d, delta=.01)[4:-4] for d in (1, 2))
    grid, x = grid[4:-4], x[4:-4]
    zero = int(np.searchsorted(grid, command))
    before = speed[zero-25:zero-4]
    initial = float(np.median(before))
    if abs(initial-target) > .1*target or np.ptp(before) > .15*target:
        raise ValueError("Нестабильная начальная скорость или промах относительно цели")
    # Симметричная производная в момент команды уже видит торможение.
    # Оцениваем наклон только по исходным кадрам до команды включительно.
    approach = (video >= command-60) & (video <= command)
    slope, _ = np.polyfit((video[approach]-command)/1000, track["x_m"][approach], 1)
    if slope < initial - max(threshold, .1*initial):
        raise ValueError("Замедление началось до команды")
    if np.min(speed[zero:]) < -threshold:
        raise ValueError("Реверс в зоне измерения")
    stop = zero + first_held(abs(speed[zero:]) <= threshold, 21, "Нет остановки на 200 мс")
    if np.any(abs(speed[stop:]) > threshold):
        raise ValueError("Движение после остановки")
    onset = zero + first_held(speed[zero:] <= initial-threshold, 4, "Нет замедления")
    if onset >= stop:
        raise ValueError("Не удалось разделить замедление и остановку")

    active = (ts >= command-250) & (ts <= grid[stop]+200)
    if any(np.max(abs(log[k][active])) > .1 for k in ("steering", "rc_steering")):
        raise ValueError("Отклонение руля")
    i = np.searchsorted(ts, command)
    rc = log["rc_throttle"]
    if rc[i-1] <= .03 or rc[i] > .03:
        raise ValueError("command_ms должен указывать на первый уход с тяги")
    braking = (ts >= command) & (ts <= grid[stop])
    output = log["throttle"][braking]
    if np.any(rc[braking] > .03) or np.any(output[np.minimum.accumulate(output) <= .03] > .03):
        raise ValueError("Повторная тяга до остановки")
    if mode == "coast":
        if np.any(abs(rc[braking]) > .03) or np.min(output) < -.03 or abs(output[-1]) > .03:
            raise ValueError("Накат требует нейтрали")
    else:
        applied = np.flatnonzero(output < -.03)
        requested = np.flatnonzero(rc[braking] < -.03)
        if len(applied) < 2 or not len(requested):
            raise ValueError("Нет устойчивого выхода торможения")
        if (applied[0] < requested[0] or np.any(np.diff(applied) != 1)
                or np.any(np.diff(requested) != 1)):
            raise ValueError("Повторное нажатие или нарушение порядка торможения")

    summary = dict(mode=mode, target_mps=target, stop_mps=threshold, initial_mps=initial,
                   drift_ppm=(scale-1)*1e6, command_ms=command, onset_ms=grid[onset],
                   stop_ms=grid[stop], reaction_ms=grid[onset]-command,
                   stop_duration_ms=grid[stop]-command, distance_m=x[stop]-x[zero],
                   braking_m=x[stop]-x[onset], peak_decel_mps2=-min(accel[zero:stop+1]))
    idx = np.searchsorted(ts, grid, side="right")-1
    synced = dict(time_ms=grid, x_m=x, speed_mps=speed, accel_mps2=accel,
                  **{k: log[k][idx] for k in FIELDS})
    return summary, synced, log


def compare(summary, synced, log):
    """Базовая модель LOS-587 с проекцией скорости на ось прямой."""
    ts = log["ts_ms"]
    if np.any(abs(log["throttle"][ts <= ts[0]+200]) > .03):
        raise ValueError("Для SIL начните лог с 200 мс покоя в нейтрали")
    grid = synced["time_ms"]
    window = (grid >= summary["command_ms"]) & (grid <= summary["stop_ms"])
    ticks = np.arange(ts[0], grid[-1]+2, 2.)
    indices = np.searchsorted(ts, ticks[:-1], side="right")-1
    for rate in (500, 2000):
        model = VehicleModel(get_profile("default"), dynamic=True)
        speeds = [0.]
        for i in indices:
            for _ in range(rate // 500):
                model.step(1/rate, log["throttle"][i], log["steering"][i])
            state = model.state
            speeds.append(state.v*np.cos(state.psi) - state.vy*np.sin(state.psi))
        predicted = np.interp(grid, ticks, speeds)
        synced[f"sil_{rate}_mps"] = predicted
        errors = (predicted-synced["speed_mps"])[window]
        summary[f"rmse_{rate}_mps"] = np.sqrt(np.mean(errors**2))
        summary[f"peak_error_{rate}_mps"] = max(abs(errors))


def save_csv(path, rows):
    with path.open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def analyze(folder, dest):
    from matplotlib.figure import Figure

    result, synced, log = measure(folder)
    compare(result, synced, log)
    dest.mkdir(parents=True, exist_ok=False)
    save_csv(dest / "synced.csv", [dict(zip(synced, row)) for row in zip(*synced.values())])
    save_csv(dest / "metrics.csv", [result])
    fig = Figure(figsize=(10, 7), layout="constrained")
    axes = fig.subplots(3, sharex=True)
    time = (synced["time_ms"]-result["command_ms"])/1000
    for ax, keys, unit in zip(axes, [("rc_throttle", "throttle"),
                                    ("speed_mps", "sil_500_mps", "sil_2000_mps"),
                                    ("accel_mps2",)], ["RC / ESC", "m/s", "m/s²"]):
        for k in keys:
            ax.plot(time, synced[k], label=k)
        for k in ("command_ms", "onset_ms", "stop_ms"):
            ax.axvline((result[k]-result["command_ms"])/1000, color="grey", ls=":")
        ax.set_ylabel(unit)
        ax.legend()
    axes[-1].set_xlabel("s")
    fig.savefig(dest / "trace.png")
    return result


def series(root, dest):
    rows, groups = [], []
    seen = set()
    for level in ("low", "high"):
        for mode in MODES:
            group = []
            for n in range(1, 4):
                name = f"{level}-{mode}-{n}"
                folder = root / name
                for source in ("telemetry.csv", "track.csv"):
                    digest = hashlib.sha256((folder / source).read_bytes()).digest()
                    if digest in seen:
                        raise ValueError(f"{name}: повторный файл {source}")
                    seen.add(digest)
                row = analyze(folder, dest / name)
                if row["mode"] != mode:
                    raise ValueError(f"{name}: неверный режим")
                rows.append(dict(run=name, **row))
                group.append(row)
            stats = dict(level=level, mode=mode, target_mps=row["target_mps"])
            for key in ("initial_mps", "reaction_ms", "distance_m", "braking_m",
                        "stop_duration_ms", "peak_decel_mps2", "rmse_500_mps", "rmse_2000_mps"):
                values = [r[key] for r in group]
                stats[key+"_mean"] = np.mean(values)
                stats[key+"_sd"] = np.std(values, ddof=1)
            groups.append(stats)
    low, high = rows[0]["target_mps"], rows[6]["target_mps"]
    if ([r["target_mps"] for r in rows] != [low]*6 + [high]*6 or low*1.1 >= high*.9):
        raise ValueError("Несогласованные целевые скорости")
    if len({r["stop_mps"] for r in rows}) != 1:
        raise ValueError("Нужен общий порог остановки")
    save_csv(dest / "runs.csv", rows)
    save_csv(dest / "groups.csv", groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("folder", type=Path)
    init.add_argument("low", type=float)
    init.add_argument("high", type=float)
    for action in ("check", "series"):
        sub = commands.add_parser(action)
        sub.add_argument("folder", type=Path)
        sub.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "init":
            prepare(args.folder, args.low, args.high)
        elif args.action == "check":
            print(analyze(args.folder, args.output))
        else:
            if args.output.exists():
                raise FileExistsError(args.output)
            series(args.folder, args.output)
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
