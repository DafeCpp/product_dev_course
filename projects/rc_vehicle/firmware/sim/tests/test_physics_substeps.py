"""LOS-585, LOS-589. Реальная модель и управляемые ответы sim_host."""

from io import StringIO
from unittest.mock import Mock, call

import pytest

from simlib.closed_loop import ClosedLoopSim
from simlib.vehicle_model import VehicleModel


@pytest.fixture
def host(monkeypatch):
    process = Mock(stdin=StringIO(), stdout=StringIO(
        "throttle,steering\n" + "0.4,-0.2\n0.1,0.3\n" * 750))
    monkeypatch.setattr("simlib.closed_loop.subprocess.Popen", Mock(return_value=process))
    return process


@pytest.mark.parametrize("options, steps_per_second", [
    ({}, 2000),
    ({"physics_dt_us": None}, 500),
])
def test_default_tick_and_boot_duration(host, options, steps_per_second):
    with ClosedLoopSim("sim_host", **options) as sim:
        sim.model.step = Mock(wraps=sim.model.step)
        assert len(sim.wait_boot_calibration()) == 1000
        assert sim.model.step.call_count == 2 * steps_per_second

        sim.model.step.reset_mock()
        assert len(sim.run(500)) == 500
        assert sim.model.step.call_count == steps_per_second
        assert all(c.args[0] == 1 / steps_per_second
                   for c in sim.model.step.call_args_list)
        frames = host.stdin.getvalue().splitlines()
        assert [f.split(",")[0] for f in frames] == ["2"] * 1500


def test_applied_commands_and_clock(host):
    with ClosedLoopSim("sim_host", physics_dt_us=500, dynamic=True) as sim:
        sim.model.step = Mock(wraps=sim.model.step)
        for _ in range(100):
            sim.step(2, 0.9, 0.8)
            sim.step(10, 0.9, 0.8)
        frames = host.stdin.getvalue().splitlines()
        assert [int(f.split(",")[0]) for f in frames] == [2, 10] * 100
        expected = [call(0.0005, 0.4, -0.2)] * 4 + [call(0.0005, 0.1, 0.3)] * 20
        assert sim.model.step.call_args_list == expected * 100


@pytest.mark.parametrize("step_us", [None, 2000, 500])
def test_matches_direct_integration(host, step_us):
    with ClosedLoopSim("sim_host", physics_dt_us=step_us, dynamic=True) as sim:
        reference = VehicleModel(sim.p, dynamic=True)
        n = 4 if step_us == 500 else 1
        for row in sim.run(200):
            for _ in range(n):
                out = reference.step(0.002 / n, row["throttle"], row["steering"])
        assert sim.model.state == reference.state
        assert sim.last_out == out


@pytest.mark.parametrize("step_us", [0, -1, 0.5, True])
def test_invalid_physics_step(step_us):
    with pytest.raises(ValueError, match="physics_dt_us"):
        ClosedLoopSim("sim_host", physics_dt_us=step_us)


@pytest.mark.parametrize("dt_ms", [0, -1, 2.5, True, 2**32, 1, 3])
def test_reject_before_host_tick(host, dt_ms):
    with ClosedLoopSim("sim_host", physics_dt_us=2000) as sim:
        with pytest.raises(ValueError):
            sim.step(dt_ms)
        assert host.stdin.getvalue() == ""
        assert sim.step(2)["throttle"] == 0.4
