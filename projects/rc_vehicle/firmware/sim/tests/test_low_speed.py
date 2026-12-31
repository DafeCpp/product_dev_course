"""LOS-580: переход между кинематикой и динамикой на малой скорости."""

import math
from dataclasses import replace
from unittest.mock import patch

import numpy as np
import pytest

from simlib.sensors import make_frame
from simlib.sim_params import SimParams
from simlib.vehicle_model import (
    VehicleModel,
    _DYNAMIC_MIN_SPEED as HI,
    _KINEMATIC_MAX_SPEED as LO,
)


def maneuver(dt, steering=0.6, mu=0.8, bank=0.0):
    m = VehicleModel(SimParams(tire_mu=mu), dynamic=True, bank_deg=bank)
    rows = []
    for i in range(round(5 / dt)):
        vy, r = m.state.vy, m.state.r
        out = m.step(dt, 0.5 if i * dt < 2 else -0.3, steering)
        s = m.state
        assert out.yaw_accel == (s.r - r) / dt
        implied = (s.vy - vy) / dt + s.v * s.r - m._bank_accel()
        if mu and not bank:
            assert abs(out.lat_accel) <= sum(m._lateral_capacity(out.long_accel)) / m.p.mass + 1e-8
        rows.append((s.v, s.vy, s.r, out.lat_accel, out.yaw_accel, out.lat_accel - implied))
    return np.array(rows)


@pytest.mark.parametrize("edge", [LO, HI])
@pytest.mark.parametrize("mu", [0.0, 0.8])
def test_one_step_limits(edge, mu):
    def sample(v):
        m = VehicleModel(SimParams(tire_mu=mu, drag_coeff=0), dynamic=True)
        s = m.state
        s.vy, s.r, s.servo_deg = 0.023, 0.25, 15
        s.v = v - 0.002 * s.vy * s.r
        branch = "_step_kinematic" if edge == LO else "_step_dynamic"
        with patch.object(m, branch, wraps=getattr(m, branch)) as pure:
            out = m.step(0.002, 0, 0.6)
            if v == edge:
                assert s.v == edge
                pure.assert_called_once_with(0.002, out.delta_rad, out.long_accel)
        return s.vy, s.r, out.lat_accel, out.yaw_accel

    expected = sample(edge)
    for sign in (-1, 1):
        assert sample(edge + sign * 1e-9) == pytest.approx(expected, abs=1e-6)


def test_symmetry():
    assert not maneuver(0.002, 0)[:, 1:].any()
    np.testing.assert_allclose(maneuver(0.002), maneuver(0.002, -0.6) * [1, -1, -1, -1, -1, -1])


def test_time_step_convergence():
    reference = maneuver(0.001)
    for ms in (1, 2, 5):
        dt = ms / 1000
        data = maneuver(dt)
        # Сравниваем в одни и те же моменты в обоих окнах 0.1–0.6 м/с.
        ref = reference[ms - 1::ms]
        window = (data[:, 0] >= 0.1) & (data[:, 0] <= 0.6)
        assert np.all(abs(data[window, :5] - ref[window, :5]) < [0.012, 0.006, 0.012, 0.16, 0.3])
        diff = np.diff(data, axis=0)
        for up in (True, False):
            mask = window[1:] & ((diff[:, 0] > 0) == up)
            peak = abs(diff[mask]).max(axis=0)
            assert peak[1] < 1.1 * dt
            assert peak[2] < 2.5 * dt
            assert peak[3] < 32 * dt
            assert abs(data[1:][mask, 4]).max() < 2.5
            assert abs(data[1:][mask, 5]).max() < 0.001


@pytest.mark.parametrize("bank", [-5, 0, 5])
@pytest.mark.parametrize("mu", [0, 0.8])
def test_support_and_balance(bank, mu):
    data = maneuver(0.002, mu=mu, bank=bank)
    assert np.isfinite(data).all()
    assert abs(data[:, 5]).max() < 0.001
    g = SimParams().gravity_ms2 * math.sin(math.radians(bank))
    v, _, r, ay, *_ = data[data[:, 0] <= LO].T
    np.testing.assert_allclose(ay, v * r + g, atol=1e-12)


def test_imu_offset():
    m = VehicleModel(SimParams(tire_mu=0.8), dynamic=True)
    offset = replace(m.p, imu_offset_x_m=0.1, imu_offset_y_m=-0.04)
    prev = np.zeros(2)
    for i in range(2500):
        out = m.step(0.002, 0.5 if i < 1000 else -0.3, 0.6)
        pair = np.array([make_frame(out, m.state.psi, p).ay for p in (m.p, offset)])
        if 0.1 <= out.speed <= 0.6:
            assert abs(pair - prev).max() < 0.01  # g
            assert (pair[1] - pair[0]) * m.p.gravity_ms2 == pytest.approx(
                0.1 * out.yaw_accel + 0.04 * out.yaw_rate**2)
        prev = pair


def test_stop_and_reverse():
    m = VehicleModel(dynamic=True)
    with patch.object(m, "_step_dynamic", wraps=m._step_dynamic) as solve:
        for throttle, n in [(0.5, 300), (0, 18000), (-0.5, 300), (0.5, 700)]:
            for _ in range(n):
                calls = solve.call_count
                out = m.step(0.002, throttle, 0.6)
                assert all(map(math.isfinite, vars(out).values()))
                if out.speed <= LO:
                    assert solve.call_count == calls
                    assert m.state.vy == 0
                    assert out.yaw_rate == pytest.approx(out.speed * math.tan(out.delta_rad) / m.p.wheelbase_L)
            if throttle == 0:
                assert abs(out.speed) + abs(out.yaw_rate) < 1e-10
            else:
                assert throttle * out.yaw_rate > 0


@pytest.mark.parametrize("center", [LO, 0.3, HI, (LO + HI) / 2])
def test_repeated_crossings_and_hold(center):
    traces = []
    for ms in (1, 2, 5):
        m = VehicleModel(SimParams(tire_mu=0.8), dynamic=True)
        m.state.servo_deg = 15
        rows = []
        dt = ms / 1000
        for i in range(5000 // ms):
            t = i * dt
            v = center + (0.04 * math.sin(2 * math.pi * t) if t < 4 else 0)
            # Задаём скорость после продольного шага при нулевой тяге.
            s = m.state
            s.v = (v - dt * s.r * s.vy) / (1 - dt * m.p.drag_coeff)
            out = m.step(dt, 0, 0.6)
            rows.append((s.vy, s.r, out.lat_accel, out.yaw_accel))
        a = np.array(rows)
        period = 1000 // ms
        np.testing.assert_allclose(a[period:2*period], a[2*period:3*period], atol=1e-10)
        assert np.all(abs(np.diff(a[period:4*period], axis=0)).max(axis=0) < dt * np.array([0.2, 0.3, 2, 5]))
        assert np.ptp(a[-period//2:], axis=0).max() < 1e-9
        traces.append(a[-1])
    np.testing.assert_allclose(traces[1:], [traces[0]] * 2, atol=1e-8)


def test_kinematic_only_trace():
    m = VehicleModel(SimParams(tire_mu=0.8), dynamic=False)
    with patch.object(m, "_step_dynamic", side_effect=AssertionError):
        for i in range(2500):
            out = m.step(0.002, 0.5 if i < 1000 else -0.3, 0.6)
            rate = out.speed * math.tan(out.delta_rad) / m.p.wheelbase_L
            cap = sum(m._lateral_capacity(out.long_accel)) / m.p.mass
            if abs(rate * out.speed) > cap:
                rate *= cap / abs(rate * out.speed)
            assert m.state.vy == 0
            assert out.yaw_rate == rate
            assert out.lat_accel == out.speed * rate


def test_relaxation_respects_remaining_grip():
    m = VehicleModel(SimParams(tire_mu=0.1), dynamic=True)
    s = m.state
    s.v, s.vy = 0.35, 0.05
    vy0 = s.vy
    out = m.step(0.002, 0, 0)
    cap = sum(m._lateral_capacity(out.long_accel)) / m.p.mass
    assert out.lat_accel == pytest.approx(-cap)
    assert (s.vy - vy0) / 0.002 + s.v * s.r == pytest.approx(-cap)


@pytest.mark.parametrize("front_share", [0.5, 0.2, 0.8])
def test_relaxation_respects_axle_moments(front_share):
    p = SimParams(tire_mu=0.1, drive_front_share=front_share)
    m = VehicleModel(p, dynamic=True)
    s = m.state
    s.v, s.r, s.accel = 0.35, 0.25, 8
    vy0, r0 = s.vy, s.r
    dt = 0.002
    out = m.step(dt, 1, 0.6)
    cap_f, cap_r = m._lateral_capacity(out.long_accel)
    force = p.mass * ((s.vy - vy0) / dt + s.v * s.r)
    moment = p.Iz * (s.r - r0) / dt
    assert force == pytest.approx(p.mass * out.lat_accel)
    assert abs((p.com_b * force + moment) / (p.com_a + p.com_b)) <= cap_f + 1e-10
    assert abs((p.com_a * force - moment) / (p.com_a + p.com_b)) <= cap_r + 1e-10
    if front_share == 0.5:
        assert cap_f == cap_r == 0
        assert s.r == r0
        assert out.yaw_accel == out.lat_accel == 0
