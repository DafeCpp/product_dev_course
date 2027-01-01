"""Regression tests for the optional pytest recorder."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from simlib import VehicleModel
from simlib.pytest_replay import Track, render


def test_downsampling_preserves_endpoints():
    car = VehicleModel()
    result = car.step(.002, .5, 0)
    track = Track()
    for _ in range(16000):
        track.record(car, .002, result)
    frames = track.export()
    assert len(frames) <= 8000
    assert frames[0][0] == .002
    assert frames[-1][0] == pytest.approx(32)


def test_escape_test_name():
    assert '</script><img' not in render([{"name": "</script><img"}])


def test_record_failed_run(tmp_path):
    case = tmp_path / "test_motion.py"
    case.write_text("""
from simlib import VehicleModel

def test_two_cars():
    a, b = VehicleModel(), VehicleModel()
    a.step(.01, 1, 0)
    b.step(.02, -1, 0)
    a.step(.01, 1, 0)
    assert False
""")
    output = tmp_path / "report.html"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "simlib.pytest_replay",
         "--force-replay", str(output), str(case)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == 1, result.stderr
    source = output.read_text(encoding="utf-8").split("const runs=", 1)[1]
    runs, _ = json.JSONDecoder().raw_decode(source)
    assert [r["status"] for r in runs] == ["failed", "failed"]
    first, second = [r["frames"] for r in runs]
    assert [f[0] for f in first] == [.01, .02]
    assert len(second) == 1
    car = VehicleModel()
    assert first[0][7] == pytest.approx(car.p.mass * car.step(.01, 1, 0).long_accel)
    assert second[0][7] < 0
