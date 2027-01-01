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


def test_wheel_frame_balance():
    import math

    from simlib import get_profile

    car = VehicleModel(get_profile("four_wheel"), dynamic=True)
    car.local_mu = (0, .8, .8, .8)
    track = Track()
    for _ in range(50):
        out = car.step(.002, 1, .6)
        track.record(car, .002, out)

    frame = json.loads(json.dumps(track.export()))[-1]
    wheels = frame[12]
    assert set(wheels) == {"FL", "FR", "RL", "RR"}
    assert wheels["FL"][2] > wheels["FR"][2] > 0
    assert wheels["FL"][3:5] == [0, 0]
    assert wheels["FR"][3] > 0
    sx = sy = sz = moment = 0.
    for contact in out.contacts:
        x, y, angle, fx, fy, normal = wheels[contact.patch.name][:6]
        assert (x, y) == (contact.patch.x, contact.patch.y)
        u = math.cos(angle) * fx - math.sin(angle) * fy
        v = math.sin(angle) * fx + math.cos(angle) * fy
        sx += u
        sy += v
        sz += normal
        moment += x * v - y * u
    assert (sx, sy) == pytest.approx(frame[7:9], abs=1e-8)
    assert moment == pytest.approx(car.p.Iz * out.yaw_accel, abs=1e-8)
    assert sz == pytest.approx(car.p.mass * car.p.gravity_ms2)
    track.record(car, 0, car.step(0, 0, 0))
    assert len(track.export()[-1]) == 12


def test_chassis_only_frame():
    car = VehicleModel()
    track = Track()
    track.record(car, .002, car.step(.002, 1, 0))
    assert len(track.export()[0]) == 12


def test_spin_and_slip_survive_decimation():
    import math

    from simlib import get_profile

    car = VehicleModel(get_profile("four_wheel"), dynamic=True)
    car.local_mu = (0, .8, .8, .8)
    car.state.accel = -3.3  # Start above the low-speed slip deadband within five steps.
    track = Track(stride=3)
    phases = [0.] * 4
    for dt in [.002, .001, .003, .002, .002]:
        out = car.step(dt, -1, 0)
        track.record(car, dt, out)
        for i, contact in enumerate(out.contacts):
            phases[i] += contact.omega * dt
    frames = track.export()
    assert len(frames) == 3
    wheels = frames[-1][12]
    for phase, contact in zip(phases, out.contacts, strict=True):
        omega, slip, angle, radius, _, _, limit = wheels[contact.patch.name][6:]
        assert omega == contact.omega < 0
        assert slip == contact.kappa
        assert angle == pytest.approx(phase % math.tau)
        assert radius == car.p.wheel_radius_m
        assert limit == pytest.approx(contact.mu * contact.normal)
    assert wheels["FL"][7] < 0
    assert wheels["FL"][10:] == [0, 0, 0]
    assert wheels["FR"][10] > 0


def test_grip_margin():
    from dataclasses import replace

    from simlib import get_profile
    from simlib.pytest_replay import grip_margin

    car = VehicleModel(get_profile("four_wheel"), dynamic=True)
    out = car.step(.002, 1, 0)
    c = replace(out.contacts[0], mu=.8, normal=10, fx=-3, fy=4)
    assert grip_margin(c) == (3, .375)
    assert grip_margin(replace(c, fx=8, fy=0)) == (0, 0)
    assert grip_margin(replace(c, mu=0)) == (0, 0)
    unlimited = replace(c, mu=float("inf"))
    assert grip_margin(unlimited) == (None, None)
    assert grip_margin(replace(unlimited, normal=0)) == (0, 0)
    track = Track()
    contacts = (unlimited, replace(unlimited, normal=0), c, replace(c, fx=8, fy=0))
    contacts = tuple(replace(sample, patch=orig.patch)
                     for sample, orig in zip(contacts, out.contacts, strict=True))
    track.record(car, .002, replace(out, contacts=contacts))
    wheels = json.loads(json.dumps(track.export(), allow_nan=False))[0][12]
    assert wheels["FL"][10:] == [None, None, None]
    assert wheels["FR"][10:] == [0, 0, 0]
    assert wheels["RL"][10:] == [3, .375, 8]
    assert wheels["RR"][10:] == [0, 0, 8]


def test_force_trails_in_browser():
    """Optional end-to-end check using a local Chromium installation."""
    import shutil

    chromium = shutil.which("chromium")
    if not chromium:
        pytest.skip("Chromium is not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    def frame(t, force):
        wheels = {name: [0.15, .09, 0, force, sign * force, 10, 0, 0, 0, .04, 0, 0, 62]
                  for name, sign in zip(("FL", "FR", "RL", "RR"), (1, -1, 1, -1))}
        return [t, 0, 0, 0, 0, 0, 0, 0, 0, 0, .15, .15, wheels]

    def run(frames):
        return dict(name="test", status="passed", car=1, frames=frames)

    # Uneven sampling. The point at t=1 is exactly on the 3 s boundary.
    data = [run([frame(t, x) for t, x in [(0, 9), (1, 2), (3.5, 3), (4, 4), (5, 8)]]),
            run([frame(0, 7), frame(1, 0)[:12], frame(2, 5), frame(3, 6)])]
    # Same force magnitude on all wheels, different limits in each frame.
    samples = []
    for i, limit in enumerate([20, 20, 20, 20, 0, None, 100]):
        row = frame(i / 10, 0)
        for name, wheel in row[12].items():
            wheel[3] = [0, 9, 10, 16, 0, 4, 19][i]
            if i == 6:
                wheel[3:5] = [-11.4, 15.2]
            wheel[12] = {"FL": limit, "RL": 20}.get(name, 100)
        samples.append(row)
    data.append(run(samples))

    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium)
        page = browser.new_page()
        page.set_content(render(data))

        def trails():
            return page.locator(".trail").evaluate_all(
                "groups => groups.map(g => Array.from(g.children, p => p.getAttribute('d')).join(''))"
            )

        initial = trails()
        assert len(initial) == 4
        assert "4.00 -4.00" in initial[0] and "4.00 4.00" in initial[1]
        assert "2.00 -2.00" in initial[0]
        assert "9.00" not in initial[0] and "8.00" not in initial[0]
        page.select_option("#trail", "1")
        assert "2.00" not in trails()[0] and "3.00" in trails()[0]
        page.select_option("#trail", "5")
        assert "9.00" in trails()[0]
        page.select_option("#trail", "0")
        assert not any(trails())
        page.select_option("#trail", "3")
        page.click("#next")
        assert "8.00" in trails()[0]
        page.click("#prev")
        assert trails() == initial
        page.select_option("#test", index=1)
        assert not any(trails())
        page.click("#next")
        assert "5.00" in trails()[0] and "7.00" not in trails()[0]
        page.select_option("#test", index=2)
        page.locator("#seek").press("End")

        def colors(index):
            return page.locator(".trail").nth(index).locator("path").evaluate_all(
                "paths => paths.map(path => path.getAttribute('stroke'))"
            )

        blue, green, yellow, red, gray = "#58baff", "#55e4ac", "#ffdb57", "#ff707a", "#a9b5ca"
        assert colors(0) == [blue, green, yellow, gray, gray, blue]
        assert set(colors(1)) == {blue}
        assert colors(2)[-1] == red
        assert page.locator(".usage span").first.inner_text() == "19,0 %"
        page.click("#prev")
        assert page.locator(".usage span").first.inner_text() == "—"
        assert colors(0)[-1] == gray
        page.click("#prev")
        assert page.locator(".usage span").first.inner_text() == "—"
        browser.close()


def test_wheel_history_in_browser():
    import shutil

    chromium = shutil.which("chromium")
    if not chromium:
        pytest.skip("Chromium is not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    def frame(t, fx, fy, limit, slip):
        row = [t, 0, 0, 0, 0, 0, 0, 0, 0, 0, .15, .15]
        wheel = [.15, .09, 0, fx, fy, 10, 0, slip, 0, .04, 0, 0, limit]
        other = [.15, -.09, 0, 1, 0, 10, 0, 0, 0, .04, 9, .9, 10]
        return [*row, dict(FL=wheel, FR=other, RL=other, RR=other)]

    frames = [frame(.1, 3, 4, 5, 0), frame(.3, 0, 0, 0, -.05),
              frame(.4, 1, 0, None, .03), frame(1, 9.5, 0, 10, 0)]
    runs = [dict(name="events", status="passed", car=1, frames=frames),
            dict(name="body", status="passed", car=2, frames=[frames[0][:12]])]
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium)
        page = browser.new_page()
        page.set_content(render(runs))
        chart = page.locator("#timeline")
        assert chart.locator(".curve").count() == 4
        assert chart.locator(".curve").first.get_attribute("d").count("M") == 2

        def band(kind, name="FL"):
            return chart.locator(f".{kind}[data-wheel={name}]").get_attribute("d")

        assert band("saturated").count("M") == 1
        assert band("sliding") and not band("sliding", "FR")
        saturated = band("saturated")
        page.select_option("#threshold", ".1")
        assert not band("sliding") and band("saturated") == saturated
        page.select_option("#threshold", ".01")
        assert band("sliding")
        # Click near the second irregularly spaced sample, then seek to the end.
        x = page.evaluate("timeX(.31)")
        chart.click(position={"x": x, "y": 45})
        assert page.input_value("#seek") == "1"
        assert page.inner_text("#historyTime") == "0,300 с"
        page.locator("#seek").press("End")
        assert page.inner_text("#historyTime") == "1,000 с"
        page.select_option("#test", index=1)
        assert chart.is_hidden()
        browser.close()
