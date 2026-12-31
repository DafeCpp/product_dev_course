"""Переход от скорости в осях корпуса к перемещению в мире."""

import math

import pytest

from simlib import SimParams, VehicleModel
from simlib.sensors import make_frame

DT = 0.002


@pytest.mark.parametrize("psi, bank, forward, left", [
    (0.0, 0, (1, 0), (0, 1)),
    (0.0, 5, (1, 0), (0, 1)),
    (math.pi / 2, -5, (0, 1), (-1, 0)),
])
def test_world_axes(psi, bank, forward, left):
    # При симметричных осях поперечный уклон даёт vy без рыскания.
    m = VehicleModel(dynamic=True, bank_deg=bank)
    s = m.state
    s.v, s.psi = 3.0, psi
    m.step(DT, 0.0, 0.0)
    assert s.psi == psi
    if bank:
        assert s.vy * bank < 0
    else:
        assert s.vy == 0
    assert (s.x, s.y) == pytest.approx(
        tuple((s.v * f + s.vy * l) * DT for f, l in zip(forward, left)),
        rel=1e-13, abs=1e-15)


@pytest.mark.parametrize("psi", [-2.4, -0.3, 0.7, 2.8])
@pytest.mark.parametrize("vy", [-0.5, 0.5])
def test_world_speed_and_direction(psi, vy):
    m = VehicleModel(dynamic=True)
    s = m.state
    s.v, s.vy, s.psi = 3.0, vy, psi
    m.step(DT, 0.0, 0.4)
    assert s.vy * vy > 0
    assert s.psi != psi
    assert math.hypot(s.x, s.y) / DT == pytest.approx(
        math.hypot(s.v, s.vy), rel=1e-13)
    # Обратная проекция на оси кузова в конце шага.
    c, t = math.cos(s.psi), math.sin(s.psi)
    assert (s.x * c + s.y * t, s.y * c - s.x * t) == pytest.approx(
        (s.v * DT, s.vy * DT), rel=1e-13)


@pytest.mark.parametrize("dynamic, throttle", [(False, 0.6), (False, -0.6), (True, -0.6)])
def test_zero_slip_matches_legacy_path(dynamic, throttle):
    m = VehicleModel(dynamic=dynamic)
    s = m.state
    x = y = 0.0
    for _ in range(500):
        m.step(DT, throttle, 0.4)
        assert s.vy == 0
        x += s.v * math.cos(s.psi) * DT
        y += s.v * math.sin(s.psi) * DT
        assert (s.x, s.y) == (x, y)
    assert s.v * throttle > 0


def test_dynamic_turn_and_mirror():
    left, right = (VehicleModel(SimParams(tire_mu=0.8), dynamic=True)
                   for _ in range(2))
    s, mirror = left.state, right.state
    x = y = old_x = old_y = 0.0
    for i in range(1500):
        steering = 0.0 if i < 1000 else 0.4
        left.step(DT, 0.6, steering)
        right.step(DT, 0.6, -steering)
        distance = math.hypot(s.v, s.vy) * DT
        direction = s.psi + math.atan2(s.vy, s.v)
        x += distance * math.cos(direction)
        y += distance * math.sin(direction)
        old_x += s.v * math.cos(s.psi) * DT
        old_y += s.v * math.sin(s.psi) * DT
        assert (s.x, s.y) == pytest.approx((x, y), abs=1e-12)
        assert (s.x, s.y, s.psi) == pytest.approx(
            (mirror.x, -mirror.y, -mirror.psi), abs=1e-12)
    assert math.hypot(s.x - old_x, s.y - old_y) > 0.1


def test_turn_preserves_body_dynamics_and_imu():
    # Эталон до исправления (5e7ff48), тот же манёвр, без дорожного шума.
    m = VehicleModel(SimParams(tire_mu=0.8), dynamic=True)
    for i in range(1500):
        out = m.step(DT, 0.6, 0.0 if i < 1000 else 0.4)
    s = m.state
    frame = make_frame(out, s.psi, m.p)
    assert (s.v, s.vy, s.r, s.psi, out.long_accel, out.lat_accel,
            out.wheel_speed, out.slip_ratio) == pytest.approx((
        3.023364327198759, -1.887379001930840, 2.393428744524558,
        2.225197155187248, 2.209192258548901, 7.527849325482520,
        3.023364327198759, 0.0), rel=1e-10)
    assert (frame.ax, frame.ay, frame.az, frame.gx, frame.gy, frame.gz,
            frame.mx, frame.my, frame.mz) == pytest.approx((
        0.225274916362764, 0.767627000604949, 1.0, 0.0, 0.0, 137.1333656265525,
        -304.3419811048636, -396.7063883241192, 0.0), rel=1e-10)
