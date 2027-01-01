"""LOS-583. Эталонные моменты, импульсы и события контакта."""

import math
from dataclasses import replace

import pytest

from simlib import SimParams, VehicleModel
from simlib.wheel_contact import solve_contact

R = 0.04
J = 0.00048
DT = 0.002
LIMIT = 11.76798


def contact(torque, *, cap=LIMIT, u=0.0, v=0.0, inertia=J, radius=R):
    return solve_contact(dt=DT, mass=3, radius=radius, inertia=inertia,
                         u=u, v=v, q=0, torque=torque, damping=0,
                         force_min=-cap, force_max=cap)


def car(*, dynamic=True, mu=0.4, inertia=J, **kwargs):
    return VehicleModel(SimParams(wheel_radius_m=R, wheel_inertia_eq_kg_m2=inertia,
                                  tire_mu=mu, **kwargs), dynamic=dynamic)


@pytest.mark.parametrize("torque, cap, fx, ax, alpha", [
    (0.396, LIMIT, 9, 3, 75),
    (-0.396, LIMIT, -9, -3, -75),
    (0.96, LIMIT, 11.76798, 3.92266, 1019.335),
    (-0.96, LIMIT, -11.76798, -3.92266, -1019.335),
    (0.396, 0, 0, 0, 825),
])
def test_control_points(torque, cap, fx, ax, alpha):
    u, v, force = contact(torque, cap=cap, u=2, v=2)
    assert (force, (v-2)/DT, (u-2)/(R*DT)) == pytest.approx((fx, ax, alpha), abs=1e-6)


def test_geometry_and_breakaway():
    assert contact(0.396, cap=0, inertia=2*J)[0] / (DT*R) == pytest.approx(412.5)
    assert contact(0.396, radius=2*R)[1] / DT == pytest.approx(0.396 / (2*R) / 3.075)
    for sign in (-1, 1):
        u, v, _ = contact(sign * (0.51779112 - 1e-8))
        assert u == v
        u, v, _ = contact(sign * (0.51779112 + 1e-8))
        assert sign * (u - v) > 0


@pytest.mark.parametrize("dynamic", [False, True])
def test_slip_hidden_only_in_telemetry(dynamic):
    m = car(dynamic=dynamic, drag_coeff=0)
    m.state.accel = 8
    out = m.step(DT, 1, 0)
    assert (out.speed, out.wheel_speed) == pytest.approx((0.00784532, 0.0815468), abs=1e-10)
    assert out.slip_ratio == 0
    out = m.step(DT, 1, 0)
    assert out.wheel_speed == pytest.approx(2 * 0.0815468)
    assert out.slip_ratio == pytest.approx(1 - out.speed / out.wheel_speed)


def test_momentum_and_energy_on_regrip():
    u, v = 5, 2
    slips = []
    for _ in range(100):
        u1, v1, force = contact(0, u=u, v=v)
        assert 3*(v1-v) == pytest.approx(force*DT, abs=1e-9)
        assert J*(u1-u)/R == pytest.approx(-R*force*DT, abs=1e-9)
        assert 3*v1**2 + 0.3*u1**2 <= 3*v**2 + 0.3*u**2 + 1e-12
        u, v = u1, v1
        slips.append(u != v)
    assert sum(slips) == 34
    assert slips == sorted(slips, reverse=True)
    assert u == v == pytest.approx(2.27272727, abs=1e-8)
    assert contact(0, u=u, v=v) == (u, v, 0)
    assert contact(-0.96, u=u, v=v)[0] < v


@pytest.mark.parametrize("mu", [0, -1, 0.4])
@pytest.mark.parametrize("inertia", [1e-12, J])
def test_passive_coast(mu, inertia):
    m = car(mu=mu, inertia=inertia)
    m.state.wheel_v = m.state.v = 8
    for _ in range(300):
        u, v = m.state.wheel_v, m.state.v
        out = m.step(0.005, 0, 0)
        assert 0 <= out.wheel_speed <= u
        assert 0 <= out.speed <= v
        if mu <= 0:
            assert out.speed == out.wheel_speed
            assert out.speed == pytest.approx(v / (1 + 0.005*2.4/(3 + inertia/R**2)))


def test_torque_reversal_and_motor_decay():
    m = car(mu=0.1)
    m.state.wheel_v, m.state.v = 6, 2
    m.state.accel = -8
    first = m.step(DT, -1, 0)
    assert first.long_accel > 0  # колёса ещё обгоняют корпус
    seen_opposite = False
    for _ in range(1800):
        out = m.step(DT, -1, 0)
        if out.wheel_speed < 0 < out.speed:
            assert out.slip_ratio < -1
            seen_opposite = True
    assert seen_opposite and out.speed < 0 and out.wheel_speed < 0
    m.step(DT, 0, 0)
    assert m.state.accel == pytest.approx(-8 * math.exp(-DT / m.p.motor_tau))


@pytest.mark.parametrize("grade", [-10, 10])
@pytest.mark.parametrize("drift", [False, True])
def test_grade_and_body_coupling(grade, drift):
    m = car(drag_coeff=0)
    m.slope_rad = math.radians(grade)
    if drift:
        m.state.r, m.state.vy = 0.5, 0.4
    q = -9.80665 * math.sin(m.slope_rad) + (0.2 if drift else 0)
    out = m.step(DT, 0, 0)
    assert out.long_accel == pytest.approx(-q/11)
    assert out.speed == out.wheel_speed == pytest.approx(DT * q * 10/11)


@pytest.mark.parametrize("share", [0, 0.5, 1])
@pytest.mark.parametrize("height", [0, 0.06])
def test_turn_impulses_and_traction(share, height):
    m = car(drive_front_share=share, com_height_m=height)
    s = m.state
    saturated = recovered = False
    for i in range(2300):
        u, v, q = s.wheel_v, s.v, s.r*s.vy
        out = m.step(DT, 1 if i < 1000 else -1 if i < 1600 else 0, 0.35)
        fx = 3 * out.long_accel
        torque = 3 * R * (s.accel - 0.8*s.wheel_v)
        assert 3*(s.v-v-DT*q) == pytest.approx(fx*DT, abs=1e-9)
        assert J*(s.wheel_v-u)/R == pytest.approx((torque-R*fx)*DT, abs=1e-9)
        nf = 14.709975 - fx * height / 0.3
        nr = 29.41995 - nf
        if s.v > 0.2:
            fy = 3 * out.lat_accel
            moment = 0.05 * out.yaw_accel
            assert math.hypot(share*fx, fy/2 + moment/0.3) <= 0.4*nf + 1e-8
            assert math.hypot((1-share)*fx, fy/2 - moment/0.3) <= 0.4*nr + 1e-8
        residual = min(0.4*nf - abs(share*fx), 0.4*nr - abs((1-share)*fx))
        assert residual >= -1e-9
        if residual < 1e-9:
            saturated = True
        if saturated and residual > 0.1:
            recovered = True
    assert recovered


@pytest.mark.parametrize("inertia", [1e-12, J/2, J, 2*J])
def test_launch_convergence(inertia):
    def trace(ms):
        m = car(inertia=inertia)
        events = []
        peak = 0
        sliding = False
        for t in range(0, 5000, ms):
            out = m.step(ms/1000, float(t < 2000), 0)
            assert all(map(math.isfinite, vars(out).values()))
            peak = max(peak, out.wheel_speed)
            if (abs(out.wheel_speed - out.speed) > 1e-8) != sliding:
                events.append(t + ms)
                sliding = not sliding
        return events, peak

    reference, peak = trace(1)
    assert len(reference) >= 2
    for ms in (2, 5):
        times, speed = trace(ms)
        assert times == pytest.approx(reference, abs=ms)
        assert speed == pytest.approx(peak, abs=0.003)
    assert trace(2) == trace(2)


def test_zero_and_invalid_intervals():
    m = car()
    m.state.v = 1  # колесо действительно стоит
    before = replace(m.state)
    out = m.step(0, 1, 1)
    assert before == m.state and out.slip_ratio == -1
    for dt in (-1, math.nan, math.inf):
        with pytest.raises(ValueError, match="dt"):
            m.step(dt, 1, 1)
        assert m.state == before
    assert m.step(DT, 0, 0).wheel_speed < 0.1
