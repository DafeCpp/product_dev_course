"""LOS-581. Независимые проверки реакций, пределов тяги и сил в повороте."""

import itertools
import math
from dataclasses import replace

import pytest

from simlib import SimParams, VehicleModel


def model(h=0.06, share=0.5, **kwargs):
    return VehicleModel(SimParams(com_height_m=h, drive_front_share=share,
                                  tire_mu=0.8, **kwargs), dynamic=True)


@pytest.mark.parametrize("ax, front, rear", [
    (0, 14.709975, 14.709975), (4, 12.309975, 17.109975), (-4, 17.109975, 12.309975),
])
def test_loads(ax, front, rear):
    m = model()
    assert m._axle_loads(ax) == pytest.approx((front, rear), abs=1e-8)
    expected = [math.sqrt((0.8 * n)**2 - (1.5 * ax)**2) for n in (front, rear)]
    assert m._lateral_capacity(ax) == pytest.approx(expected)
    assert m._lateral_capacity(-ax) == pytest.approx(expected[::-1])


def test_height_and_geometry():
    for h in (0, 0.03, 0.06):
        m = model(h, com_a=0.1, com_b=0.3, wheelbase_L=0.35)
        assert m._axle_loads(2) == pytest.approx(
            (29.41995 * 0.75 - 6*h/0.4, 29.41995 * 0.25 + 6*h/0.4), abs=1e-8)


@pytest.mark.parametrize("share, low, high, static", [
    (1, -4.66983, 3.38160, 3.92266),
    (0, -3.38160, 4.66983, 3.92266),
    (0.5, -5.94342, 5.94342, 7.84532),
])
def test_limits_and_onset(share, low, high, static):
    assert model(0, share)._traction_limits() == pytest.approx((-static, static), abs=1e-5)
    assert model(0.06, share)._traction_limits() == pytest.approx((low, high), abs=1e-5)
    for sign, bound in ((-1, low), (1, high)):
        for excess in (-0.01, 0.1):
            # Стационарная команда исключает лаг мотора и сопротивление на старте.
            demand = bound + sign * excess
            m = model(share=share, motor_deadzone=0, drag_coeff=0)
            m.state.accel = demand
            out = m.step(0.002, demand / 8, 0)
            assert out.long_accel == pytest.approx(bound if excess > 0 else demand, abs=1e-5)
            # При малом избытке тяги кузов догоняет колёса за этот же тик.
            assert abs(out.long_accel) <= abs(demand)


def test_balance_grid():
    for mass, height, share, grade, bank in itertools.product(
            (1, 3, 5), (0, 0.06, 0.25, 0.8), (0, 0.2, 0.5, 1), (-10, 0, 10), (0, 6)):
        m = model(height, share, mass=mass, com_a=0.1, com_b=0.15)
        m.slope_rad, m.bank_rad = map(math.radians, (grade, bank))
        weight = mass * 9.80665 * math.cos(m.slope_rad) * math.cos(m.bank_rad)
        low, high = m._traction_limits()
        assert low < 0 < high
        for ax in (low, low/2, 0, high/2, high):
            fx = mass * ax
            nf, nr = m._axle_loads(ax)
            assert min(nf, nr) >= 0
            assert nf + nr == pytest.approx(weight, abs=1e-8)
            assert 0.1*nf - 0.15*nr + height*fx == pytest.approx(0, abs=1e-8)
            margins = [0.8*nf - abs(share*fx), 0.8*nr - abs((1-share)*fx)]
            assert min(margins) >= -1e-8
            if ax in (low, high):
                assert min(margins) < 1e-8


@pytest.mark.parametrize("direction", [-1, 1])
def test_wheel_lift_and_nonpositive_coefficient(direction):
    # При h/L = 1.25 коэффициент ведущей оси равен 0, выше — отрицателен.
    for h in (0.375, 0.6):
        m = model(h, 0 if direction == 1 else 1)
        m.state.accel = direction * 8
        out = m.step(0.002, direction, 0)
        assert out.long_accel == pytest.approx(direction * 9.80665 * 0.15 / h)
        unloaded = 0 if direction == 1 else 1
        assert m._axle_loads(out.long_accel)[unloaded] == pytest.approx(0, abs=1e-10)
        assert m._lateral_capacity(out.long_accel)[unloaded] == pytest.approx(0, abs=1e-10)


def test_sliding_reversal_and_regrip():
    m = model(share=1)
    events = set()
    for gas, ticks in [(1, 500), (-1, 1200), (0, 800), (1, 1400)]:
        for _ in range(ticks):
            v = m.state.v
            out = m.step(0.002, gas, 0)
            ax = out.long_accel
            assert -4.66984 <= ax <= 3.38161
            if out.wheel_speed != out.speed:
                assert (out.wheel_speed - out.speed) * ax > 0
                assert out.slip_ratio * ax > 0
                assert ax == pytest.approx(3.38160 if ax > 0 else -4.66983, abs=1e-5)
                if gas < 0 and ax > 0:
                    events.add("old_slip")
            else:
                assert out.slip_ratio == 0
                if gas == 0 and v < 0 and ax > 0:
                    events.add("coast")
            if abs(v) > 0.1 and abs(ax) > 0.1:
                events.add((v > 0, ax > 0))
    assert events == {"old_slip", "coast", (True, True), (True, False),
                      (False, True), (False, False)}


@pytest.mark.parametrize("grade", [-10, 10])
@pytest.mark.parametrize("hold, drift", [(False, False), (True, False), (True, True)])
def test_contact_force_on_grade(grade, hold, drift):
    m = model(motor_deadzone=0, drag_coeff=0)
    m.slope_rad, m.bank_rad = map(math.radians, (grade, 5))
    gravity = 9.80665 * math.sin(m.slope_rad)
    ax = gravity if hold else 0
    s = m.state
    s.v, s.accel = 1.0, ax
    if drift:
        s.r, s.vy = 0.5, 0.4
    out = m.step(0.002, ax / 8, 0)
    assert out.speed == pytest.approx(1 + 0.002 * (ax - gravity + (0.2 if drift else 0)))
    assert out.long_accel == pytest.approx(ax)
    normal = 29.41995 * math.cos(m.slope_rad) * math.cos(m.bank_rad)
    assert m._axle_loads(out.long_accel)[0] == pytest.approx(normal/2 - 0.6*ax, abs=1e-8)


@pytest.mark.parametrize("share", [0, 0.5, 1])
def test_turn_and_transition(share):
    left, right = model(share=share), model(share=share)
    for i in range(1750):
        gas = 0.6 if i < 1250 else 0 if i < 1500 else -0.5
        a = left.step(0.002, gas, 0.35)
        b = right.step(0.002, gas, -0.35)
        assert all(map(math.isfinite, vars(a).values()))
        assert (a.speed, a.lat_accel, a.yaw_rate) == (b.speed, -b.lat_accel, -b.yaw_rate)
        fx = 3 * a.long_accel
        fy = 3 * a.lat_accel
        moment = 0.05 * a.yaw_accel
        nf, nr = 14.709975 - fx*0.2, 14.709975 + fx*0.2
        if a.speed > 0.2:
            assert math.hypot(share*fx, fy/2 + moment/0.3) <= 0.8*nf + 1e-8
            assert math.hypot((1-share)*fx, fy/2 - moment/0.3) <= 0.8*nr + 1e-8


def test_kinematic_grip():
    m = model()
    m.dynamic = False
    m.state.v, m.state.accel, m.state.servo_deg = 5, 8, 25
    out = m.step(0.002, 1, 1)
    assert out.long_accel == 4
    assert out.lat_accel == pytest.approx(sum(
        math.sqrt((0.8*n)**2 - 6**2) for n in (12.309975, 17.109975)) / 3)


@pytest.mark.parametrize("mu", [0, -1])
def test_unlimited_and_repeatable(mu):
    p = SimParams(tire_mu=mu)
    cars = [VehicleModel(replace(p, com_height_m=h), dynamic=True) for h in (0, 0.06, 0.06)]
    for i in range(1800):
        a, b, c = [m.step(0.002, 1 if i < 800 else -1, 0.6) for m in cars]
        assert a == b == c
        assert cars[0].state == cars[1].state == cars[2].state


@pytest.mark.parametrize("spin, bound", [(1, -4.66983), (-1, 3.38160)])
def test_opposite_limit_on_regrip(spin, bound):
    m = model(share=1)
    m.state.accel = -8 * spin
    m.state.wheel_v = 0.001 * spin
    m._wheels_spinning = True
    m._spin_dir = spin
    out = m.step(0.002, -spin, 0)
    assert out.long_accel == pytest.approx(bound, abs=1e-5)
    assert out.wheel_speed == out.speed
    assert out.slip_ratio == 0
