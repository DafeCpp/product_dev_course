"""LOS-582. Контрольные точки, равновесие сил и сходимость бокового шага."""

import json
import math
from dataclasses import replace

import pytest

from simlib import SimParams, VehicleModel, lateral
from simlib.lateral import axle_force
from simlib.profiles import ProfileError, load_profile, save_profile
from simlib.sensors import make_frame

P = SimParams(tire_mu=0.8, tire_shape_c=1.5)
D = 11.76798


def test_reference():
    for deg, expected in [(0, 0), (1, 1.04459), (5, 4.93282), (10, 8.46769),
                          (15, 10.43808), (29.19612, D), (40, 11.56247), (60, 10.95201)]:
        for sign in (-1, 1):
            f, _ = axle_force(math.radians(deg)*sign, 60, D, 1.5)
            assert f == pytest.approx(sign*expected, abs=1e-5)
    assert axle_force(1, 0, D, 1.5) == (0, 0)
    assert axle_force(1, 60, 0, 1.5) == (0, 0)
    assert axle_force(1e-6, 60, D, 1.5)[0]/1e-6 == pytest.approx(60, rel=1e-4)


@pytest.mark.parametrize("c", [1.01, 1.25, 1.5, 1.99])
def test_slope_and_peak(c):
    peak = math.tan(math.pi/(2*c))*c*D/60
    def force(x):
        return axle_force(x, 60, D, c)[0]
    assert force(peak) == pytest.approx(D)
    assert 0 < force(peak/2) < force(peak) > force(peak*2) > 0
    for x in (0, 0.001, peak/2, peak, 2*peak, -2*peak):
        slope = axle_force(x, 60, D, c)[1]
        assert slope == pytest.approx((force(x+1e-6)-force(x-1e-6))/2e-6, abs=1e-7)
        if x == peak:
            assert abs(slope) < 1e-10
        if abs(x) > peak:
            assert slope < 0


@pytest.mark.parametrize("bad", [True, -1, 0.5, 1, 2, 2.1, math.inf, math.nan, "1.5"])
def test_profile(tmp_path, bad):
    path = tmp_path / "tires.json"
    save_profile(P, path)
    assert load_profile(path) == P
    data = json.loads(path.read_text())
    del data["params"]["tire_shape_c"]
    path.write_text(json.dumps(data))
    assert load_profile(path) == replace(P, tire_shape_c=0)
    data["params"]["tire_shape_c"] = bad
    path.write_text(json.dumps(data))
    with pytest.raises(ProfileError, match="tire_shape_c"):
        load_profile(path)
    with pytest.raises(ValueError, match="tire_shape_c"):
        replace(P, tire_shape_c=bad)


def test_combined():
    for sign in (-1, 1):
        m = VehicleModel(P)
        assert m._lateral_capacity(sign*0.6*P.gravity_ms2*0.8) == pytest.approx((9.414384,)*2)
        assert m._lateral_capacity(sign*m._traction_limits()[1]) == (0, 0)
    for h in (0, 0.06):
        for mu in (0.4, 0.8, 1.6):
            for share in (0, 0.5, 1):
                p = replace(P, tire_mu=mu, com_height_m=h, drive_front_share=share)
                m = VehicleModel(p, dynamic=True)
                for bound in m._traction_limits():
                    for frac in (0, 0.6, 1-1e-12, 1):
                        ax = bound*frac
                        for n, s, d in zip(m._axle_loads(ax), m._drive_shares(),
                                           m._lateral_capacity(ax)):
                            fx = ax*p.mass*s
                            assert abs(fx) <= mu*n+1e-8
                            for alpha in (-1, 0, 0.1, 1):
                                fy = axle_force(alpha, 60, d, 1.5)[0]
                                assert math.hypot(fx, fy) <= mu*n+1e-8
    assert VehicleModel(replace(P, com_height_m=0.06))._axle_loads(30)[0] == 0


@pytest.mark.parametrize("vy", [0.01, 2.5, -4.0])
def test_balance_and_imu(vy):
    p = replace(P, Caf=50, Car=70, com_a=0.12, com_b=0.18, com_height_m=0.06,
                imu_offset_x_m=0.04, imu_offset_y_m=0.01)
    m = VehicleModel(p, dynamic=True, bank_deg=4)
    s = m.state
    s.v, s.vy, s.r = 3, vy, 0.7
    dt = 0.002
    o = m.step(dt, 0.4, -0.5)
    af = o.delta_rad - math.atan2(s.vy+p.com_a*s.r, s.v)
    ar = -math.atan2(s.vy-p.com_b*s.r, s.v)
    df, dr = m._lateral_capacity(o.long_accel)
    ff = df*math.sin(1.5*math.atan(50*af/(1.5*df)))
    fr = dr*math.sin(1.5*math.atan(70*ar/(1.5*dr)))
    assert m.lateral_stats.splits == 0
    assert m.lateral_stats.iterations <= lateral._MAX_ITER
    assert abs(s.vy-vy-dt*((ff+fr)/3+m._bank_accel()-s.v*s.r)) < 1e-8
    assert abs(s.r-0.7-dt*(0.12*ff-0.18*fr)/p.Iz) < 1e-8
    assert o.lat_accel == pytest.approx((ff+fr)/3)
    assert o.yaw_accel == pytest.approx((0.12*ff-0.18*fr)/p.Iz)
    frame = make_frame(o, s.psi, p, bank_rad=m.bank_rad)
    assert frame.ay*p.gravity_ms2 == pytest.approx(o.lat_accel+0.04*o.yaw_accel-0.01*s.r**2)


def test_split_and_failure(monkeypatch):
    monkeypatch.setattr(lateral, "_MAX_ITER", 2)
    m = VehicleModel(P, dynamic=True)
    m.state.v = 2
    o = m.step(0.01, 0.5, 0.5)
    stats = m.lateral_stats
    assert stats.splits == 3 and stats.iterations <= 14
    assert max(stats.residual_vy, stats.residual_r) <= 1e-10
    assert m.state.psi == o.yaw_rate*0.01
    assert m.state.servo_deg == 6
    # Сравнение с четырьмя отдельными боковыми шагами при тех же vx, δ и Fx.
    ref = VehicleModel(P, dynamic=True)
    ref.state.v = o.speed
    monkeypatch.setattr(lateral, "_MAX_ITER", 12)
    ay = [ref._step_dynamic(0.0025, o.delta_rad, o.long_accel) for _ in range(4)]
    assert o.lat_accel == pytest.approx(sum(ay)/4)
    assert o.yaw_accel == pytest.approx(ref.state.r/0.01)
    monkeypatch.setattr(lateral, "_MAX_ITER", 0)
    with pytest.raises(RuntimeError, match="LOS-582"):
        m.step(0.002, 0, 1)
    assert m.lateral_stats.splits == lateral._MAX_DEPTH


def test_small_signal_and_damping():
    for c in (0, 1.5):
        m = VehicleModel(replace(P, tire_shape_c=c), dynamic=True)
        m.state.v = 3
        m.state.vy = 0.00001
        o = m.step(0.002, 0, 0)
        assert 0 < m.state.vy < 0.00001
        if not c:
            linear = o.lat_accel
        else:
            assert o.lat_accel == pytest.approx(linear, rel=1e-7)


@pytest.mark.parametrize("dynamic,mu", [(False, 0.8), (True, 0), (True, -1)])
def test_disabled(dynamic, mu):
    models = [VehicleModel(replace(P, tire_mu=mu, tire_shape_c=c), dynamic) for c in (0, 1.5)]
    for _ in range(600):
        a, b = [m.step(0.002, 0.5, 0.5) for m in models]
        assert a == b


def test_mirror_reversal():
    def run(sign):
        m = VehicleModel(P, dynamic=True)
        for gas, steer, count in [(0.6, 0.35, 1000), (0, 0.35, 250), (-0.5, -0.5, 900),
                                  (0.6, 0.5, 900), (0.6, 0, 500)]:
            for _ in range(count):
                o = m.step(0.002, gas, sign*steer)
                assert abs(o.lat_accel) <= P.gravity_ms2*0.8 + 1e-8
                if o.speed <= 0.2:
                    assert m.lateral_stats is None and m.state.vy == 0
                yield o.speed, sign*o.yaw_rate, sign*o.lat_accel
    trace = list(run(1))
    assert trace == list(run(-1)) == list(run(1))
    assert min(v for v, _, _ in trace) < 0 < trace[-1][0]


@pytest.mark.parametrize("edge", [0.2, 0.5])
def test_transition(edge):
    def sample(v):
        m = VehicleModel(replace(P, drag_coeff=0), dynamic=True)
        m.state.v, m.state.servo_deg = v, 10
        o = m.step(0.002, 0, 0.4)
        return o.lat_accel, o.yaw_accel
    assert sample(edge-1e-9) == pytest.approx(sample(edge+1e-9), abs=1e-5)


@pytest.mark.parametrize("height", [0.0, 0.06])
@pytest.mark.parametrize("sign", [-1, 1])
def test_spinning_axle_uses_transmitted_force(height, sign):
    p = replace(P, com_height_m=height, drive_front_share=0.7,
                tire_mu=0.4, max_accel=30, motor_tau=0.001)
    m = VehicleModel(p, dynamic=True)
    m.state.v = 3
    m.state.servo_deg = 12
    o = m.step(0.002, sign, 0.5)
    assert sign*o.slip_ratio > 0
    assert o.long_accel == pytest.approx(m._traction_limits()[int(sign > 0)])
    ff = (p.com_b*p.mass*o.lat_accel+p.Iz*o.yaw_accel)/p.wheelbase_L
    for fy, n, share in zip((ff, p.mass*o.lat_accel-ff),
                            m._axle_loads(o.long_accel), m._drive_shares()):
        fx = p.mass*o.long_accel*share
        assert abs(fx) <= p.tire_mu*n+1e-8
        assert math.hypot(fx, fy) <= p.tire_mu*n+1e-8
