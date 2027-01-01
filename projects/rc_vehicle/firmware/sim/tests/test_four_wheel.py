"""LOS-590: independent controls, invariants and integration boundaries."""

import math
from dataclasses import replace

import pytest

from simlib import (
    ClosedLoopSim,
    VehicleModel,
    find_sim_host,
    get_profile,
    load_profile,
    save_profile,
)
from simlib.four_wheel import geometry, solve, weighted
from simlib.vesc_config import HIMOTO_SIL

P = get_profile("four_wheel")


def car(**changes):
    return VehicleModel(replace(P, **changes), dynamic=True)


def drive(m, dt=0.002, steering=0.0, accel=3.3):
    # Constant torque from the first-order actuator at equilibrium.
    m.state.accel = accel
    throttle = math.copysign(0.05 + 0.95 * abs(accel) / 8, accel)
    return m.step(dt, throttle, steering)


@pytest.mark.parametrize("sign", [1, -1])
def test_rolling_circle(sign):
    patches = geometry(P, sign * math.atan(0.3))
    expected = [(18.24585, 23.95438), (15.38847, 28.26327), (0, 22.75), (0, 27.25)]
    for i, w in enumerate(patches):
        vx, vy = w.velocity(1, sign * 0.15, sign)
        assert vy == pytest.approx(0, abs=1e-12)
        assert (sign * math.degrees(w.delta), vx / 0.04) == pytest.approx(
            expected[i if sign > 0 else i ^ 1], abs=1e-5
        )
        x, y, mz = w.wrench(3, 2)
        assert x + sign * (y * 0.15 + mz) == pytest.approx(3 * vx + 2 * vy)


def test_geometry_and_moment():
    patches = geometry(replace(P, ackermann=0, rear_track_m=0.2), 0.4)
    assert patches[0].delta == patches[1].delta == 0.4
    assert patches[2].y == 0.1
    for side in (1, -1):
        forces = [w.wrench(2 - side * math.copysign(1, w.y), 0) for w in geometry(P, 0)]
        fx, fy, mz = map(sum, zip(*forces))
        assert (fx, fy, mz, mz / P.Iz) == pytest.approx((8, 0, 0.36 * side, 7.2 * side))


@pytest.mark.parametrize("dt", [0.001, 0.002, 0.005])
def test_straight_against_group(dt):
    m = car()
    old = VehicleModel(replace(P, four_wheel=0, wheel_inertia_eq_kg_m2=0.00048), True)
    for _ in range(100):
        a, b = drive(m, dt), drive(old, dt)
        assert (a.speed, a.long_accel, a.wheel_speed, m.state.x) == pytest.approx(
            (b.speed, b.long_accel, b.wheel_speed, old.state.x), abs=1e-8
        )
        assert (a.long_accel, a.yaw_rate) == pytest.approx((3, 0), abs=1e-8)
        for c in a.contacts:
            assert (
                c.normal,
                c.normal * c.mu,
                c.torque,
                c.fx,
                c.omega,
                c.kappa,
            ) == pytest.approx(
                (7.3549875, 5.88399, 0.099, 2.25, a.speed / 0.04, 0), abs=1e-8
            )
    assert a.contacts[0].omega == pytest.approx(75 * dt * 100)


@pytest.mark.parametrize("sign", [1, -1])
def test_one_motor(sign):
    m = VehicleModel(P, True, vesc=replace(HIMOTO_SIL, gear_ratio=8.0))
    m.state.omega = tuple(sign * i for i in (20, 40, 30, 50))
    shaft = weighted(geometry(P, 0), m.state.omega)
    assert shaft == sign * 35
    for torque in (0.4, -0.4):
        assert sum(
            w.weight * torque * i for w, i in zip(geometry(P, 0), m.state.omega)
        ) == pytest.approx(shaft * torque)
    m.step(0.002, 0, 0)
    assert m.vesc.last.erpm == pytest.approx(sign * 5347.61, abs=0.01)
    assert m.vesc.time_us == 2000


@pytest.mark.parametrize("share", [0, 0.5, 1])
def test_free_spin_and_hidden_slip(share):
    m = car(drive_front_share=share)
    m.local_mu = (0,) * 4
    m.state.omega = (20, -20, 20, -20)
    o = m.step(0.002, 0, 0)
    assert o.slip_ratio == 0 and o.max_abs_slip == 1 and o.worst_wheel == "FL"
    o = drive(m)
    assert [w.torque for w in o.contacts] == pytest.approx(
        [0.198 * share] * 2 + [0.198 * (1 - share)] * 2
    )
    assert all(w.fx == w.fy == 0 and w.mode == "free" for w in o.contacts)
    m.local_mu = None
    for _ in range(100):
        o = drive(m, accel=0)
    assert o.max_abs_slip < 1e-8


def test_reorder_and_unloaded():
    def permute(order):
        def pick(xs):
            return tuple(xs[i] for i in order)

        return solve(
            P,
            0.002,
            pick(geometry(P, 0.1)),
            pick((10, 20, 30, 40)),
            pick((0.2, 0.3, 0.5, 0.9)),
            (1, 0.02, 0.1),
            0.2,
            0,
            (0, 0),
            lambda _: (0, 3 * P.gravity_ms2),
        )

    a, b = permute([0, 1, 2, 3]), permute([3, 1, 0, 2])
    assert a.velocity == pytest.approx(b.velocity, abs=1e-10)
    assert a.wrench == pytest.approx(b.wrench, abs=1e-9)
    assert a.contacts[0].fx == a.contacts[0].fy == 0
    assert a.contacts[0].omega > 10


@pytest.mark.parametrize("shape", [0, 1.4])
def test_mirror_and_balance(shape):
    a, b = [car(com_height_m=0.06, tire_shape_c=shape) for _ in range(2)]
    a.local_mu = (0.2, 0.8, 0.2, 0.8)
    b.local_mu = (0.8, 0.2, 0.8, 0.2)
    for i in range(400):
        steer = 0.4 if i < 200 else -1
        left, right = [m.step(0.001, 1, cmd) for m, cmd in ((a, steer), (b, -steer))]
        assert (
            a.state.v,
            a.state.x,
            a.state.y,
            a.state.vy,
            a.state.psi,
            a.state.r,
        ) == pytest.approx(
            (b.state.v, b.state.x, -b.state.y, -b.state.vy, -b.state.psi, -b.state.r),
            abs=1e-8,
        )
        assert sum(c.normal for c in left.contacts) == pytest.approx(3 * P.gravity_ms2)
        assert left.contacts[0].normal == pytest.approx(
            3 * P.gravity_ms2 / 4 - 0.3 * left.long_accel
        )
        assert left.residual <= 1e-9 and left.evaluations < 550
        for j, c in enumerate(left.contacts):
            assert c.omega == pytest.approx(right.contacts[j ^ 1].omega, abs=1e-8)
            assert math.hypot(c.fx, c.fy) <= c.mu * c.normal + 1e-8
            assert c.fy * c.vy <= 1e-10
        fx, fy, mz = map(sum, zip(*(c.patch.wrench(c.fx, c.fy) for c in left.contacts)))
        assert (left.long_accel, left.lat_accel, left.yaw_accel) == pytest.approx(
            (fx / 3, fy / 3, mz / 0.05)
        )


def test_energy_on_coast():
    m = car()
    s = m.state
    s.v, s.vy, s.r, s.omega = 2, 0.2, 1, (20, 30, 80, 40)

    def energy():
        return (
            3 * (s.v**2 + s.vy**2)
            + 0.05 * s.r**2
            + 0.00012 * sum(w * w for w in s.omega)
        ) / 2

    for _ in range(100):
        before = energy()
        m.step(0.002, 0, 0)
        assert energy() <= before + 1e-10


def test_reverse_and_step_convergence():
    def run(dt):
        m = car()
        for duration, accel in ((0.25, 3.3), (0.5, -3.3), (0.5, 3.3)):
            for _ in range(round(duration / dt)):
                o = drive(m, dt, 0.3, accel)
                assert all(abs(c.alpha) <= math.pi / 2 for c in o.contacts)
                assert math.isfinite(o.yaw_accel)
            assert accel * o.speed > 0
        return m.state.x, m.state.y, m.state.psi

    ref = run(0.001)
    for dt in (0.002, 0.005):
        assert run(dt) == pytest.approx(ref, abs=0.01)


def test_profile_reset_and_validation(tmp_path):
    path = tmp_path / "car.json"
    save_profile(P, path, name="control")
    assert load_profile(path) == P
    with pytest.raises(ValueError):
        VehicleModel(P)
    for field, v in {
        "Iz": 0,
        "wheelbase_L": 0.4,
        "front_track_m": 100,
        "rear_track_m": math.nan,
        "wheel_inertia_kg_m2": 0,
        "drive_front_share": 1.1,
        "ackermann": 2,
    }.items():
        with pytest.raises(ValueError):
            car(**{field: v})
    m = car()
    one = drive(m)
    before = replace(m.state)
    m.step(0, 1, 1)
    assert before == m.state
    m.local_mu = (1, 2, 3)
    with pytest.raises(ValueError):
        drive(m)
    m.reset()
    assert drive(m) == one


@pytest.mark.skipif(not find_sim_host(), reason="sim_host unavailable")
def test_closed_loop():
    with ClosedLoopSim(
        find_sim_host(), params=P, dynamic=True, sensor_noise=False, physics_dt_us=2000
    ) as sim:
        sim.wait_boot_calibration()
        rows = sim.run(250, rc_throttle=0.45, rc_steering=0)
        assert sim.model.state.v > 0 and rows[-1]["failsafe"] == 0
        assert len(sim.last_out.contacts) == 4


def test_rejected_step_is_atomic(monkeypatch):
    def fail(*args):
        raise RuntimeError("no convergence")

    monkeypatch.setattr("simlib.four_wheel.solve", fail)
    for config in (None, HIMOTO_SIL):
        m = VehicleModel(P, True, vesc=config)
        before = replace(m.state)
        with pytest.raises(RuntimeError, match="no convergence"):
            m.step(0.002, 0.6, 0.3)
        assert before == m.state
        if config:
            assert m.vesc.time_us == 0


def test_local_ice_and_restored_grip():
    m = car()
    drive(m)
    m.local_mu = (0, 0.8, 0.8, 0.8)
    for _ in range(50):
        out = drive(m)
    assert out.worst_wheel == "FL"
    assert out.contacts[0].fx == out.contacts[0].fy == 0
    assert [c.mode for c in out.contacts] == ["free", "roll", "roll", "roll"]
    m.local_mu = None
    for _ in range(100):
        out = drive(m)
    assert out.max_abs_slip == 0


def test_curve_and_unlimited():
    m = car(tire_shape_c=1.5)
    m.state.v = 2
    m.state.vy = 0.6
    m.state.omega = (50,) * 4
    o = m.step(0.002, 0, 0)
    from simlib.lateral import axle_force

    for c in o.contacts:
        expected, _ = axle_force(c.alpha, 60, c.mu * c.normal * 2, 1.5)
        assert 2 * c.fy == pytest.approx(expected)
    m = car(tire_mu=0)
    assert drive(m, accel=8).long_accel > 7


def test_replay_same_commands():
    from simlib.validation import simulate

    commands = ([0.6] * 20, [0.3] * 20, [0.002] * 20)
    a = simulate(P, *commands, dynamic=True)
    b = simulate(P, *commands, dynamic=True)
    for key in a:
        assert (a[key] == b[key]).all()
