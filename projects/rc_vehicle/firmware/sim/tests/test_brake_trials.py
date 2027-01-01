"""LOS-602. Синтетическое движение с известным тормозным путём."""

import csv
import json

import numpy as np
import pytest

from reports.brake_trials import FIELDS, measure, prepare, series


def record(folder, fault=""):
    cfg = json.loads((folder / "run.json").read_text())
    cfg.update(command_ms=2000, stop_mps=.05, straight_verified=True,
               esc_evidence="synthetic", log_sync_ms=[100, 3900],
               video_sync_ms=[600.1, 4403.9])
    repeat = int(folder.name[-1])
    speed = cfg["target_mps"]
    brake = cfg["mode"] == "brake"
    duration = .5 if brake else 1.
    if fault == "sharp":
        duration = .05
    with (folder / "telemetry.csv").open("w") as log, (folder / "track.csv").open("w") as track:
        log.write(",".join(FIELDS)+"\n")
        track.write("video_ms,x_m\n")
        for ms in range(0, 4001, 10):
            t = (ms-2000)/1000
            gas = .3 if 500 <= ms < 2000 else 0
            if brake and 0 <= t < duration and fault != "neutral":
                gas = -.2
            row = dict.fromkeys(FIELDS, 0)
            row.update(ts_ms=ms, rc_throttle=gas, cmd_throttle=gas, throttle=gas,
                       rc_ok=1, az=1+repeat*.001, gx=speed)
            if fault == "failsafe" and ms == 2100:
                row["failsafe_active"] = 1
            log.write(",".join(map(str, row.values()))+"\n")
            if fault == "early":
                t += .09
            u = min(t, duration)
            x = speed*(u-max(u, 0)**2/(2*duration))
            if t < -1:
                x = speed*(-1.25 + max(0, t+1.5)**2)
            x += repeat*.01
            if fault == "reverse":
                x -= max(t-duration, 0)
            if fault != "gap" or not 2010 <= ms <= 2100:
                track.write(f"{500+ms*1.001},{x}\n")
    (folder / "run.json").write_text(json.dumps(cfg))


def test_full_session(tmp_path):
    root, dest = tmp_path / "session", tmp_path / "out"
    prepare(root, 1, 2)
    with pytest.raises(FileExistsError):
        prepare(root, 1, 2)
    for folder in root.iterdir():
        if folder.is_dir():
            record(folder)
    series(root, dest)
    with (dest / "runs.csv").open() as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 12
    for row in rows:
        duration = .5 if row["mode"] == "brake" else 1.
        assert float(row["distance_m"]) == pytest.approx(
            float(row["target_mps"])*duration/2, abs=.005)
        assert abs(float(row["stop_duration_ms"])-1000*duration) <= 60
        assert float(row["drift_ppm"]) == pytest.approx(-999.001, abs=.001)
        assert np.isfinite(float(row["rmse_2000_mps"]))
        assert (dest / row["run"] / "trace.png").is_file()
    assert len((dest / "groups.csv").read_text().splitlines()) == 5


@pytest.mark.parametrize("fault,reason", [("neutral", "торможения"), ("gap", "разрыв"),
                                          ("reverse", "Реверс"), ("failsafe", "failsafe"),
                                          ("early", "до команды")])
def test_bad_record(tmp_path, fault, reason):
    root = tmp_path / "session"
    prepare(root, 1, 2)
    folder = root / "low-brake-1"
    record(folder, fault)
    with pytest.raises(ValueError, match=reason):
        measure(folder)


def test_duplicate_is_not_a_repeat(tmp_path):
    root, dest = tmp_path / "session", tmp_path / "out"
    prepare(root, 1, 2)
    record(root / "low-coast-1")
    source = root / "low-coast-1" / "telemetry.csv"
    (root / "low-coast-2" / source.name).write_bytes(source.read_bytes())
    with pytest.raises(ValueError, match="повторный"):
        series(root, dest)
    assert not (dest / "groups.csv").exists()


@pytest.mark.parametrize("changes", [
    {"esc_evidence": ""}, {"straight_verified": False}, {"command_ms": 1990},
    {"target_mps": 2}, {"video_sync_ms": [800, 4400]}, {"log_sync_ms": [100, 100]},
    {"stop_mps": 0}, {"mode": "coast"},
])
def test_bad_annotation(tmp_path, changes):
    root = tmp_path / "session"
    prepare(root, 1, 2)
    folder = root / "low-brake-1"
    record(folder)
    path = folder / "run.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | changes))
    with pytest.raises(ValueError):
        measure(folder)


def test_sharp_braking_at_command_is_valid(tmp_path):
    root = tmp_path / "session"
    prepare(root, 1, 2)
    folder = root / "low-brake-1"
    record(folder, "sharp")
    result, _, _ = measure(folder)
    assert result["initial_mps"] == pytest.approx(1)
    assert result["distance_m"] == pytest.approx(.025, abs=.001)
