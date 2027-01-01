"""LOS-592 — vertical mechanics, coupled contacts and IMU."""

import math
from dataclasses import replace

import numpy as np
import pytest
from scipy.linalg import eigh
from scipy.signal import find_peaks

from simlib import (
    ClosedLoopSim,
    RoadNoiseModel,
    VehicleModel,
    find_sim_host,
    get_profile,
    load_profile,
    make_frame,
    save_profile,
)
from simlib.imu_timing import ImuSampler, ImuTiming
from simlib.sensors import suspension_imu
from simlib.suspension import Midpoint, Motion, Suspension, VerticalError, bump
from simlib.vesc_config import HIMOTO_SIL

P = get_profile("suspension")
G = P.gravity_ms2
ZERO = (0.0,) * 4


def advance(s, m, fx=0.0, fy=0.0, dt=0.001):
    return s.prepare(m, dt, ZERO, ZERO, G).solve(fx, fy, True)


def test_profile(tmp_path):
    path = tmp_path / "new.json"
    save_profile(P, path)
    assert load_profile(path) == P
    for changes in (
        {"ks_front": 0},
        {"ct_front": -1},
        {"kt_front": math.nan},
        {"Ixx_s": 0},
        {"unsprung_mass_rear": 0.75},
        {"cs_front": math.inf},
        {"lateral_load_transfer": 1},
        {"four_wheel": 0},
        {"droop_rear": 0},
        {"imu_offset_z_m": math.nan},
    ):
        with pytest.raises(ValueError):
            replace(P, **changes)
    with pytest.raises(ValueError):
        Suspension(replace(P, bump_front=0.0001), G).equilibrium(fy=18)


@pytest.mark.parametrize("bank", [0, 10])
def test_rest(bank):
    m = VehicleModel(P, True, bank_deg=bank)
    start = m.motion
    if not bank:
        assert start == Motion()
        s = m.suspension
        assert s.n0 == pytest.approx([7.3549875] * 4, abs=1e-8)
        assert s.s0 == pytest.approx([6.3743225] * 4, abs=1e-8)
        assert s.n0 / s.kt == pytest.approx([0.00073549875] * 4)
    for _ in range(1000):
        o = m.step(0.01, 0, 0)
    assert m.motion.q == pytest.approx(start.q, abs=1e-12)
    assert m.motion.v == pytest.approx(start.v, abs=1e-12)
    assert m.state.y == m.state.x == 0
    f = make_frame(o, 0, P, bank_rad=m.bank_rad)
    assert (f.gx, f.gy, f.gz) == pytest.approx((0, 0, 0), abs=1e-10)
    if not bank:
        assert (f.ax, f.ay, f.az) == pytest.approx((0, 0, 1), abs=1e-14)
    before = m.motion
    m.step(0, 1, 1)
    assert before == m.motion
    m.reset()
    assert start == m.motion


@pytest.mark.parametrize(
    "fx,fy,roll,pitch,loads",
    [
        (0, 18, 0.03666666667, 0, (-3, 3, -3, 3)),
        (12, 0, 0, -0.0088, (-1.2, -1.2, 1.2, 1.2)),
        (-12, 0, 0, 0.0088, (1.2, 1.2, -1.2, -1.2)),
    ],
)
def test_forced(fx, fy, roll, pitch, loads):
    s = Suspension(P, G)
    z = advance(s, s.equilibrium(fx, fy), fx, fy)
    assert z.normals == pytest.approx(s.n0 + loads, abs=1e-7)
    assert z.motion.q[1:3] == pytest.approx((roll, pitch), abs=1e-9)
    z = advance(s, Motion(), fx, fy, 1e-9)
    assert z.acceleration[1:3] == pytest.approx((fy * 3, -fx * 1.2), abs=1e-6)
    for _ in range(1300):
        z = advance(s, z.motion, fx, fy)
        a = np.array(z.acceleration)
        assert sum(z.normals) == pytest.approx(
            3 * G + s.mass[0] * a[0] + s.mass[3:] @ a[3:], abs=1e-8
        )
        assert (s.mass[1] * a[1], s.mass[2] * a[2]) == pytest.approx(
            (s.y @ z.springs + 0.06 * fy, -s.x @ z.springs - 0.06 * fx), abs=1e-8
        )
    assert z.motion.q[1:3] == pytest.approx((roll, pitch), rel=0.01, abs=1e-6)
    assert z.normals == pytest.approx(s.n0 + loads, rel=0.01)


def test_asymmetric_trim_and_modes():
    p = replace(P, unsprung_mass_rear=0.17, ks_front=1200, rear_track_m=0.22)
    s = Suspension(p, G)
    assert s.arms.T @ s.s0 == pytest.approx([s.mass[0] * G, 0, 0], abs=1e-9)
    z = advance(s, s.equilibrium(fy=6), fy=6)
    assert s.y @ z.normals == pytest.approx(-0.36)
    assert s.x @ z.normals == pytest.approx(0, abs=1e-9)
    kf = 1200 * 1e4 / 11200 * 0.18**2
    kr = 1000 * 1e4 / 11000 * 0.22**2
    assert -s.y[:2] @ z.normals[:2] == pytest.approx(0.36 * kf / (kf + kr))
    s = Suspension(P, G)
    K = np.diag([4000, 32.4, 90, 11000, 11000, 11000, 11000])
    K[:3, 3:] = [[-1000] * 4, [-90, 90, -90, 90], [150, 150, -150, -150]]
    K[3:, :3] = K[:3, 3:].T
    expected = eigh(
        K, np.diag([2.6, 0.02, 0.05, 0.1, 0.1, 0.1, 0.1]), eigvals_only=True
    )
    assert s.frequencies == pytest.approx(np.sqrt(expected) / math.tau)
    assert s.max_dt * max(s.frequencies) <= 1 / 18


@pytest.mark.parametrize(
    "k,freq,tp", [(1, 6.40586, 0.07968), (2, 6.75237, 0.07577), (3, 52.7857, None)]
)
def test_constrained_modes(k, freq, tp):
    s = Suspension(replace(P, cs_front=0, cs_rear=0) if k == 3 else P, G)
    # Pinned hubs (or body for wheel hop). Restrict the production midpoint
    # equations to the free coordinate, discard constraint reactions.
    m = Motion()
    trace = []
    step = 0.0005 if k == 3 else 0.002
    for _ in range(400):
        trial = s.prepare(m, step, ZERO, ZERO, G)
        force = 1.0
        a = (trial.rhs[k] + force) / trial.matrix[k, k]
        v = np.zeros(7)
        q = np.zeros(7)
        v[k] = m.v[k] + step * a
        q[k] = m.q[k] + step / 2 * (m.v[k] + v[k])
        m = Motion(tuple(q), tuple(v))
        trace.append(q[k])
    peaks = find_peaks(trace)[0]
    zeta = s.C[k, k] / (2 * math.sqrt(s.K[k, k] * s.mass[k]))
    assert 1 / (
        step * np.mean(np.diff(peaks)) * math.sqrt(1 - zeta**2)
    ) == pytest.approx(freq, rel=0.03)
    if tp:
        assert 0.002 * (peaks[0] + 1) == pytest.approx(tp, rel=0.03)


@pytest.mark.parametrize("damping", [0, 10])
def test_energy(damping):
    s = Suspension(replace(P, cs_front=damping, cs_rear=damping), G)
    m = Motion((0.0005, 0.001, 0, 0, 0, 0, 0))

    def energy(m):
        return (m.q @ s.K @ m.q + s.mass @ np.square(m.v)) / 2

    initial = energy(m)
    for _ in range(500):
        o = advance(s, m)
        v = (np.array(m.v) + o.motion.v) / 2
        assert energy(m) - energy(o.motion) == pytest.approx(
            0.001 * (v @ s.C @ v), abs=1e-12
        )
        m = o.motion
    if damping:
        assert energy(m) < initial * 0.01
    else:
        assert energy(m) == pytest.approx(initial, abs=1e-12)


def test_stops_gap_and_recovery():
    s = Suspension(replace(P, ct_front=2), G)
    for sign in (-1, 1):
        m = Motion((sign * 0.014, 0, 0, 0, 0, 0, 0))
        z = advance(s, m)
        spring = (
            z.springs[0]
            - s.s0[0]
            - 1000 * z.travel[0]
            - 10 * (s.D @ np.array(z.motion.v))[0] / 2
        )
        assert spring * sign < 0
        # A discontinuous damper at touchdown can require subdivisions.
        car = VehicleModel(replace(P, ct_front=2), True)
        car.motion = m
        for _ in range(450):
            z = car.step(0.002, 0, 0).vertical
        assert max(abs(np.array(z.travel))) < 0.0001
    m = Motion((0, 0, 0, 0.004, 0, 0, 0), (0, 0, 0, -0.2, 0, 0, 0))
    z = advance(s, m)
    assert z.gap[0] > 0 and z.normals[0] == 0
    m = Motion(v=(0, 0, 0, 5, 0, 0, 0))
    z = advance(s, m, dt=0.00001)
    assert z.gap[0] == z.normals[0] == 0


def rolling(speed, road, p=P):
    m = VehicleModel(p, True, road=road)
    m.state.v = speed
    m.state.omega = (speed / 0.04,) * 4
    return m


@pytest.mark.parametrize("direction", [1, -1])
def test_axle_delay(direction):
    m = rolling(2 * direction, lambda x, y, t, i: bump(direction * x - 0.35))
    events = {}
    for _ in range(200):
        z = m.step(0.002, 0, 0).vertical
        for i, h in enumerate(z.road):
            if h > 0:
                events.setdefault(i, m.motion.time)
        assert abs(z.motion.q[1]) < 1e-10
    assert events[2] - events[0] == pytest.approx(0.15 * direction, abs=0.002)
    assert events[1] == events[0] and events[2] == events[3]


def test_stopped_diagonal():
    m = VehicleModel(P, True, road=lambda x, y, t, i: 0.001 if x * y > 0 else 0.0)
    for _ in range(300):
        z = m.step(0.002, 0, 0).vertical
        assert z.road == (0.001, 0, 0, 0.001)
        assert z.motion.q[1:3] == pytest.approx([0.0, 0.0], abs=1e-9)
    assert z.motion.q[0] == pytest.approx(0.0005, abs=0.00002)


def test_mirror_and_contact_limit():
    a, b = [
        rolling(2, lambda x, y, t, i, sign=sign: bump(x - 0.35) if sign * y > 0 else 0)
        for sign in (1, -1)
    ]
    a.local_mu = (0.25, 0.8, 0.25, 0.8)
    b.local_mu = (0.8, 0.25, 0.8, 0.25)
    for i in range(230):
        throttle = 0.6 if i < 100 else -0.6
        o = a.step(0.002, throttle, 0.3)
        r = b.step(0.002, throttle, -0.3)
        assert o.transfer is None
        assert a.motion.q[1] == pytest.approx(-b.motion.q[1], abs=1e-8)
        assert o.lat_accel == pytest.approx(-r.lat_accel, abs=1e-8)
        assert o.vertical.normals == pytest.approx(
            [r.vertical.normals[j] for j in (1, 0, 3, 2)], abs=1e-7
        )
        for _, leaf in o.substeps:
            z = leaf.vertical
            for j, c in enumerate(leaf.contacts):
                assert math.hypot(c.fx, c.fy) <= c.mu * z.normals[j] + 1e-9
            assert leaf.residual <= 1e-9 and z.iterations <= 12
    assert o.long_accel < 0 and a.motion.q[2] > 0


def test_free_spin_recontact():
    m = VehicleModel(
        replace(P, tire_mu=0),
        True,
        road=lambda x, y, t, i: -bump(2 * t, 0.009, 0.08) if i == 0 else 0.0,
    )
    lifted = False
    for _ in range(100):
        o = m.step(0.002, 0.4, 0)
        for _, leaf in o.substeps:
            c = leaf.contacts[0]
            if leaf.vertical.gap[0] > 0:
                lifted = True
                assert c.normal == c.fx == c.fy == 0
                assert c.torque > 0 and c.omega > 0
    assert lifted and o.contacts[0].normal > 0


def test_imu_offsets_and_mount():
    m = VehicleModel(P, True)
    o = m.step(0.001, 0, 0)
    z = o.vertical
    pitch = replace(o, vertical=replace(z, acceleration=(0, 0, 10, 0, 0, 0, 0)))
    f = make_frame(pitch, 0, replace(P, imu_offset_x_m=0.1))
    assert f.az == pytest.approx(1 - 1 / G)
    rate = replace(o, yaw_rate=2)
    f = make_frame(rate, 0, replace(P, imu_offset_x_m=0.1, imu_offset_y_m=0.05))
    assert (f.ax * G, f.ay * G) == pytest.approx((-0.4, -0.2))
    f = make_frame(pitch, 0, replace(P, imu_offset_z_m=0.05))
    assert f.ax == pytest.approx(0.5 / G)
    f = make_frame(o, 0, replace(P, imu_pitch_deg=90))
    assert (f.ax, f.ay, f.az) == pytest.approx((-1, 0, 0), abs=1e-12)
    tilted = replace(
        o,
        vertical=replace(
            z, motion=Motion((0, 0.1, 0, 0, 0, 0, 0), (0, 0, 1, 0, 0, 0, 0))
        ),
    )
    f = make_frame(tilted, 0, P)
    assert f.ay == pytest.approx(math.sin(0.1))
    assert (f.gy, f.gz) == pytest.approx((math.degrees(1), 0), abs=1e-9)
    assert f.mx == pytest.approx(P.mag_field_mga)
    m.slope_rad = 0.1
    o = m.step(0.001, 0, 0)
    f = make_frame(o, 0, P, slope_rad=0.1)
    assert f.mz < 0
    assert o.speed < 0 and f.az == pytest.approx(
        math.cos(0.1) + o.vertical.acceleration[0] / G, abs=1e-6
    )


def test_imu_timing_and_noise():
    m = VehicleModel(P, True, road=lambda x, y, t, i: bump(2 * t) if i == 0 else 0)
    sampler = ImuSampler(ImuTiming(), m, None)
    sampler.read(m.step(0, 0, 0))
    for _ in range(30):
        samples = []
        for _ in range(2):
            o = m.step(0.001, 0, 0)
            sampler.advance(1000, o)
            samples.append(suspension_imu(o, P, 0, 0)[0])
        f = sampler.read(o)
        assert (f.ax, f.ay, f.az) == pytest.approx(np.mean(samples, axis=0))
    a = make_frame(o, 0, P)
    b = make_frame(o, 0, P, road_noise=RoadNoiseModel(P, 12))
    assert b == make_frame(o, 0, P, road_noise=RoadNoiseModel(P, 12))
    assert a.az != b.az and a.gx == b.gx and abs(a.gx) > 1
    assert (a.mx, a.my, a.mz) == (b.mx, b.my, b.mz)


def test_vesc_rollback(monkeypatch):
    m = VehicleModel(P, True, vesc=HIMOTO_SIL)
    for _ in range(50):
        m.step(0.005, 0, 0)
    m.step(0.002001, 0.7, 0.2)
    assert m.vesc.time_us == 252001
    assert m.motion.time == pytest.approx(0.252001)
    before = replace(m.state), m.motion
    solve = Midpoint.solve

    def fail(self, *args, **kwargs):
        if self.m.time > 0.2525:
            raise VerticalError("test")
        return solve(self, *args, **kwargs)

    monkeypatch.setattr(Midpoint, "solve", fail)
    with pytest.raises(VerticalError):
        m.step(0.002, 0.7, 0.3)
    assert (m.state, m.motion) == before and m.vesc.time_us == 252001
    with pytest.raises(ValueError):
        m.step(1, 0, 0)


def test_dt_convergence():
    def trace(dt):
        m = rolling(2, lambda x, y, t, i: bump(x - 0.35) if y > 0 else 0.0)
        rows = []
        for _ in range(round(0.35 / dt)):
            o = m.step(dt, 0.0, 0.0)
            rows.append(m.motion.q[:3])
            assert o.residual < 1e-9
            assert len(o.substeps) <= 5
        return np.array(rows)

    ref = trace(0.00025)
    for step in (4, 8, 20):
        diff = abs(trace(0.00025 * step) - ref[step - 1 :: step])
        assert np.all(diff.max(axis=0) < [0.000002, 0.00002, 0.00001])


def test_common_mode_and_plane_rotation():
    m = VehicleModel(P, True, road=lambda x, y, t, i: bump(t, 0.002, 0.1))
    for _ in range(150):
        o = m.step(0.002, 0, 0)
        assert np.max(abs(np.array(m.motion.q[1:3]))) < 1e-10
    m.slope_rad = 0.0002
    o = m.step(0.002, 0, 0)
    f = make_frame(o, 0, P, slope_rad=m.slope_rad)
    assert f.gy == pytest.approx(math.degrees(-0.1 + m.motion.v[2]), abs=1e-6)
    assert f.mz < 0
    m.slope_rad += 0.01
    assert m.step(0.002, 0, 0).vertical.outside


@pytest.mark.skipif(not find_sim_host(), reason="sim_host не собран")
def test_suspension_host():
    with ClosedLoopSim(
        find_sim_host(),
        P,
        dynamic=True,
        imu_timing=ImuTiming(),
        sensor_noise=False,
        vesc=HIMOTO_SIL,
        physics_dt_us=1000,
    ) as sim:
        sim.wait_boot_calibration()
        sim.run(250, rc_throttle=0.5, rc_steering=0.2)
        assert sim.model.state.v > 0
        assert sim.model.motion.time == pytest.approx(sim.model.vesc.time_us / 1e6)
        assert sim.last_out.vertical is not None


def test_stiff_left_bump():
    """LOS-592 replay fixture. A stiffer spring gives a brief real unloading."""
    m = rolling(
        2,
        lambda x, y, t, i: bump(x - 0.35) if y > 0 else 0.0,
        replace(P, ks_front=2000, ks_rear=2000),
    )
    air = 0.0
    for _ in range(500):
        o = m.step(0.002, 0, 0)
        for dt, leaf in o.substeps:
            if min(leaf.vertical.normals) == 0:
                air += dt
                for c in leaf.contacts:
                    if not c.normal:
                        assert c.fx == c.fy == 0
            assert not leaf.vertical.outside
    assert 0.006 < air < 0.010
    assert min(o.vertical.normals) > 7.0


def test_moving_base_work():
    s = Suspension(P, G)
    m = Motion()

    def energy(m, r):
        return (
            s.mass @ np.square(m.v)
            + s.ks @ np.square(s.D @ m.q)
            + s.kt @ np.square(r - m.q[3:])
        ) / 2

    for i in range(100):
        r0, r1 = (np.full(4, bump(t * 0.001, 0.001, 0.1)) for t in (i, i + 1))
        z = s.prepare(m, 0.001, r0, r1, G).solve(0, 0, True)
        v = (np.array(m.v) + z.motion.v) / 2
        work = (np.array(z.normals) - s.n0) @ (r1 - r0)
        assert energy(z.motion, r1) - energy(m, r0) == pytest.approx(
            work - 0.001 * (v @ s.C @ v), abs=1e-12
        )
        m = z.motion
