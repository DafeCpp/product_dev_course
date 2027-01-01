"""LOS-588. Временная шкала и фактические кадры на входе sim_host."""

import math
from io import StringIO
from unittest.mock import Mock

import pytest

from simlib import ClosedLoopSim, ImuTiming, SimParams, StepOutput, VehicleModel, find_sim_host
from simlib.imu_timing import ImuSampler


@pytest.fixture
def host(monkeypatch):
    process = Mock()

    def start(*args, **kwargs):
        process.stdin = StringIO()
        process.stdout = StringIO("throttle,steering\n" + "0.5,-0.2\n"*3000)
        return process

    monkeypatch.setattr("simlib.closed_loop.subprocess.Popen", start)
    return process


def frames(host):
    return [list(map(float, line.split(","))) for line in host.stdin.getvalue().splitlines()]


@pytest.mark.parametrize("hz", [100, 500, 1000])
def test_three_clocks(host, hz):
    period = 1_000_000 // hz
    with ClosedLoopSim("host", imu_timing=ImuTiming(period_us=period)) as sim:
        sim.model.step = Mock(wraps=sim.model.step)
        for i in range(501):
            sim.step(2, 0.1, 0.2)
            read = sim.imu.last_read
            assert read.read_us == 2000*i
            assert read.samples_taken == 1 + read.read_us//period
            assert read.available_us == read.measured_us == read.read_us//period*period
            assert read.fresh == (read.read_us % period == 0)
        assert sim.model.step.call_count == 4*501
        assert all(c.args == (0.0005, 0.5, -0.2) for c in sim.model.step.call_args_list)
        assert len(frames(host)) == 501


def test_hold_noisy_sample_but_not_commands(host):
    with ClosedLoopSim("host", imu_timing=ImuTiming(period_us=10000), wifi_keepalive=True) as sim:
        sim.step(2, 0.1, 0.2)
        sim.step(2, with_mag=False)
        sim.step(6, -0.4, -0.5)
        sim.step()
        a, b, c, d = frames(host)
        assert a[1:7] == b[1:7] == c[1:7] != d[1:7]
        assert a[7:11] == c[7:11] and b[7:11] == [0]*4
        assert a[11:14] == [1, 0.1, 0.2] and b[11:14] == [0]*3
        assert c[11:14] == [1, -0.4, -0.5] and c[0] == 6 and c[14] == 1


def test_delayed_mid_tick_measurement(host):
    timing = ImuTiming(period_us=1000, delay_us=1000, average_accel=False)
    with ClosedLoopSim("host", sensor_noise=False, imu_timing=timing) as sim:
        sim.model.step = Mock(side_effect=[StepOutput(i, 0, i, 0, 0) for i in range(1, 13)])
        sim.step()
        assert sim.imu.last_read.measured_us is None
        sim.step()
        assert sim.imu.last_read.measured_us == 1000
        assert sim.imu.last_read.available_us == 2000
        sim.step()
        assert sim.imu.last_read.measured_us == 3000
        a, b, c = frames(host)
        assert a[1] == 0
        assert b[1]*sim.p.gravity_ms2 == pytest.approx(2)
        assert c[6] == pytest.approx(math.degrees(6))


def test_average_before_read_with_imu_offset(host):
    p = SimParams(imu_offset_x_m=0.1)
    with ClosedLoopSim("host", params=p, sensor_noise=False,
                       imu_timing=ImuTiming(period_us=4000)) as sim:
        sim.model.step = Mock(side_effect=[StepOutput(i, -i, i, 0, 0, yaw_accel=3*i)
                                          for i in range(1, 13)])
        sim.run(3)
        f = frames(host)[2]
        assert f[1]*p.gravity_ms2 == pytest.approx(4.5-0.1*sum(i*i for i in range(1, 9))/8)
        assert f[2]*p.gravity_ms2 == pytest.approx(-4.5+0.3*4.5)
        assert f[6] == pytest.approx(math.degrees(8))


def test_reordered_delivery_never_rolls_back():
    sampler = ImuSampler(ImuTiming(1000, 2000, 2000), VehicleModel(), None)
    # Отсчёты 0, 1000, 2000, 3000 доступны в 4000, 2000, 2000, 7000.
    sampler._rng.randint = Mock(side_effect=[2000, -1000, -2000, 2000, 2000])
    out = StepOutput(0, 0, 0, 0, 0)
    sampler.read(out)
    for i in range(1, 5):
        sampler.advance(1000, StepOutput(i, 0, 0, 0, 0))
        frame = sampler.read(out)
        assert sampler.last_read.measured_us == (None if i == 1 else 2000)
        assert sampler.last_read.fresh == (i == 2)
        if i >= 2:
            assert frame.ax == pytest.approx(2/9.80665)


def test_jitter_seed_and_causality(host):
    def trace(seed):
        with ClosedLoopSim("host", noise_seed=42,
                           imu_timing=ImuTiming(1000, 1500, 2400, seed)) as sim:
            history = []
            for _ in range(100):
                sim.step()
                r = sim.imu.last_read
                if r.measured_us is not None:
                    assert r.measured_us <= r.available_us <= r.read_us
                    assert r.available_us-r.measured_us <= 3900
                history.append(r)
            return history, frames(host)
    first = trace(42)
    assert first == trace(42)
    assert first[0] != trace(43)[0]


def test_non_multiple_period_no_drift(host):
    with ClosedLoopSim("host", imu_timing=ImuTiming(1300), sensor_noise=False) as sim:
        for i in range(501):
            sim.step()
            r = sim.imu.last_read
            target = i*2000//1300*1300
            assert r.measured_us == (target+499)//500*500
            assert r.samples_taken == 1+target//1300


@pytest.mark.parametrize("key,value", [("period_us", 0), ("period_us", True),
                                        ("delay_us", -1), ("jitter_us", 1.5),
                                        ("seed", -2), ("average_accel", 1)])
def test_bad_options(key, value):
    with pytest.raises(ValueError, match=key):
        ImuTiming(**{key: value})


def test_invalid_period_before_tick(host):
    with pytest.raises(ValueError, match="period_us"):
        ClosedLoopSim("host", imu_timing=ImuTiming(400))
    with ClosedLoopSim("host", physics_dt_us=None, imu_timing=ImuTiming(2000)) as sim:
        with pytest.raises(ValueError, match="period_us"):
            sim.step(3)
        assert not host.stdin.getvalue()
        sim.step()
        assert sim.imu.last_read.read_us == 0


def test_legacy_frames_when_aligned(host):
    with ClosedLoopSim("host", noise_seed=23, dynamic=True) as sim:
        sim.run(100)
        expected = frames(host)
    with ClosedLoopSim("host", noise_seed=23, dynamic=True,
                       imu_timing=ImuTiming(average_accel=False)) as sim:
        sim.run(100)
        assert frames(host) == expected


@pytest.mark.skipif(not find_sim_host(), reason="sim_host не собран")
@pytest.mark.parametrize("period", [10000, 2000, 1000])
def test_interactive_host(period):
    with ClosedLoopSim(find_sim_host(), imu_timing=ImuTiming(period, 1500, 300, seed=7),
                       sensor_noise=False) as sim:
        sim.wait_boot_calibration()
        sim.run(250, rc_throttle=0.5, rc_steering=0.2)
        assert sim.model.state.v > 0
        assert sim.imu.last_read.read_us == 2498000
