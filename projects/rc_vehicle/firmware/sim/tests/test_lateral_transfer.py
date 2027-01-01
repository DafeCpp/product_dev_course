"""LOS-591 analytical fixtures and coupled contact checks."""

import itertools
import math
from dataclasses import replace

import pytest

from simlib import VehicleModel, get_profile, load_profile, save_profile
from simlib import four_wheel as fw
from simlib.load_transfer import distribute
from simlib.vesc_config import HIMOTO_SIL

P = replace(get_profile("four_wheel"), com_height_m=0.06, lateral_load_transfer=1)
G = 9.80665


@pytest.mark.parametrize(
    "ax,ay,share,tf,tr,bank,normals",
    [
        (0, 0, 0.5, 0.18, 0.18, 0, (7.35499,) * 4),
        (0, 6, 0.5, 0.18, 0.18, 0, (4.35499, 10.35499) * 2),
        (0, -6, 0.5, 0.18, 0.18, 0, (10.35499, 4.35499) * 2),
        (-4, 6, 0.6, 0.18, 0.18, 0, (4.95499, 12.15499, 3.75499, 8.55499)),
        (0, 6, 0.6, 0.16, 0.20, 0, (3.30499, 11.40499, 5.19499, 9.51499)),
        (
            0,
            G * math.sin(math.radians(10)),
            0.5,
            0.18,
            0.18,
            10,
            (6.39180, 8.09470) * 2,
        ),
        (0, 10, 0.8, 0.18, 0.18, 0, (0, 14.70998, 4.70998, 10)),
        (0, 16, 0.5, 0.18, 0.18, 0, (0, 14.70998) * 2),
    ],
)
def test_control(ax, ay, share, tf, tr, bank, normals):
    p = replace(P, lateral_moment_front_share=share, front_track_m=tf, rear_track_m=tr)
    m = VehicleModel(p, True, bank_deg=bank)
    z = distribute(p, *m._axle_loads(ax), 3 * ay)
    assert z.normals == pytest.approx(normals, abs=1e-5)
    if ay == 10:
        assert (z.front, z.rear, z.residual) == pytest.approx(
            (1.32389775, 0.47610225, 0), abs=1e-8
        )
        assert z.unloaded == (True, False, False, False)
        assert not z.at_limit
    if ay == 16:
        assert z.outside and z.at_limit
        assert z.residual == pytest.approx(0.2322045, abs=1e-8)


def test_balance_grid():
    for a, h, ax, ay, share in itertools.product(
        (0.10, 0.20),
        (0, 0.03, 0.06),
        (-100, -3, 0, 3, 100),
        (-18, -3, 0, 3, 18),
        (0, 0.4, 1),
    ):
        p = replace(
            P,
            com_a=a,
            com_b=0.3 - a,
            com_height_m=h,
            lateral_moment_front_share=share,
            front_track_m=0.16,
            rear_track_m=0.20,
        )
        m = VehicleModel(p, True, slope_deg=7, bank_deg=-12)
        z = distribute(p, *m._axle_loads(ax), 3 * ay)
        fl, fr, rl, rr = z.normals
        n = 3 * G * math.cos(math.radians(7)) * math.cos(math.radians(12))
        nf = min(n, max(0.0, (n * (0.3 - a) - 3 * h * ax) / 0.3))
        assert min(z.normals) >= 0
        assert (fl + fr, rl + rr) == pytest.approx((nf, n - nf), abs=1e-8)
        moment = 0.08 * (fr - fl) + 0.10 * (rr - rl)
        cap = 0.08 * nf + 0.1 * (n - nf)
        assert moment == pytest.approx(min(cap, max(-cap, 3 * h * ay)), abs=1e-8)
        assert moment + z.residual == pytest.approx(3 * h * ay, abs=1e-8)
        assert z.ltr[2] == pytest.approx((fr + rr - fl - rl) / n, abs=1e-8)
        for total, ltr in zip((z.nf, z.nr), z.ltr[:2]):
            assert (ltr is None) == (total == 0)
        if ax == 0 and abs(ay) <= 3:
            assert fr - fl == pytest.approx(2 * share * 3 * h * ay / 0.16, abs=1e-8)
            assert rr - rl == pytest.approx(
                2 * (1 - share) * 3 * h * ay / 0.2, abs=1e-8
            )
    assert distribute(P, 0, 0, 0).ltr == (None, None, None)


@pytest.mark.parametrize("sign", (-1, 1))
def test_lift_and_support_boundary(sign):
    p = replace(P, lateral_moment_front_share=0.8)

    def loads(ay):
        return distribute(p, 1.5 * G, 1.5 * G, sign * 3 * ay)

    for threshold in (1.32389775 / (0.8 * 0.18), 14.709975):
        low, at, high = [loads(threshold + x) for x in (-1e-6, 0, 1e-6)]
        assert high.normals == pytest.approx(low.normals, abs=3e-6)
        assert at.ltr[0] == pytest.approx(sign)
        if threshold < 10:
            assert not any(low.unloaded) and sum(at.unloaded) == 1
            assert not high.at_limit
        else:
            assert not low.at_limit and at.at_limit and not at.outside
            assert high.outside and high.residual * sign > 0
    assert loads(16).residual == pytest.approx(sign * 0.2322045)


@pytest.mark.parametrize("sign", (-1, 1))
def test_bank_hold_and_no_support(sign):
    m = VehicleModel(P, True, bank_deg=10 * sign)
    for _ in range(10):
        o = m.step(0.002, 0, 0)
        assert (m.state.y, m.state.vy, m.state.r) == (0, 0, 0)
        assert o.lat_accel == pytest.approx(sign * G * math.sin(math.radians(10)))
        assert o.transfer.ltr[2] == pytest.approx(
            sign * 2 * 0.06 / 0.18 * math.tan(math.radians(10))
        )
    m.local_mu = (0,) * 4
    o = m.step(0.002, 0, 0)
    assert sign * m.state.vy < 0
    assert o.transfer.requested == o.lat_accel == 0
    m.reset()
    m.bank_rad = 0
    assert m.step(0.002, 0, 1).transfer.ltr == (0, 0, 0)


@pytest.mark.parametrize("shape", [0, 1.4])
def test_actual_contact_force_including_steered_traction(shape):
    p = replace(P, tire_shape_c=shape, lateral_moment_front_share=0.65)
    a, b = [VehicleModel(p, True, bank_deg=sign * 5) for sign in (1, -1)]
    for i in range(350):
        steer = 0.4 if i < 100 else -0.4
        gas = 1 if i < 200 else -1
        a.local_mu = (0 if 110 < i < 140 else 0.6, 0.8, 0.6, 0.8)
        b.local_mu = (0.8, a.local_mu[0], 0.8, 0.6)
        old = a.state.vy
        left, right = [m.step(0.002, gas, u) for m, u in ((a, steer), (b, -steer))]
        z = left.transfer
        fl, fr, rl, rr = z.normals
        assert right.transfer.normals == pytest.approx((fr, fl, rr, rl), abs=1e-8)
        assert right.transfer.ltr == pytest.approx([-x for x in z.ltr], abs=1e-8)
        assert right.transfer.front == pytest.approx(-z.front, abs=1e-8)
        fy = sum(
            c.fx * math.sin(c.patch.delta) + c.fy * math.cos(c.patch.delta)
            for c in left.contacts
        )
        assert z.requested == pytest.approx(0.06 * fy, abs=1e-8)
        assert fy / 3 == pytest.approx(
            (a.state.vy - old) / 0.002
            + a.state.r * a.state.v
            + G * math.sin(math.radians(5)),
            abs=1e-8,
        )
        assert left.residual <= 1e-9
        for c in left.contacts:
            assert math.hypot(c.fx, c.fy) <= c.mu * c.normal + 1e-8
            assert math.hypot(c.fx, c.lateral_capacity) == pytest.approx(
                c.mu * c.normal, abs=1e-8
            )


def test_reversal_and_countersteer():
    for speed in (2, -2):
        m = VehicleModel(P, True)
        m.state.v = speed
        m.state.omega = (speed / 0.04,) * 4
        m.state.vy = -0.4
        o = m.step(0.002, 0, -1)
        assert o.delta_rad < 0 and o.transfer.fy > 0 and o.transfer.ltr[2] > 0


@pytest.mark.parametrize("dt", [0.001, 0.002, 0.005])
def test_lift_recovers_without_chatter(dt):
    p = replace(P, lateral_moment_front_share=1, com_height_m=0.18, tire_mu=1.3)
    m = VehicleModel(p, True)
    m.state.v = 3
    m.state.omega = (75,) * 4
    flags = []
    for i in range(round(2 / dt)):
        t = i * dt
        before = m.state.omega
        o = m.step(dt, 0, 0.4 * min(t / 0.5, 1, (2 - t) / 0.5))
        flags.append(o.transfer.unloaded[0])
        assert not o.transfer.at_limit
        if flags[-1]:
            c = o.contacts[0]
            assert c.normal == c.fx == c.fy == c.lateral_capacity == 0
            assert c.omega == pytest.approx(before[0], abs=1e-8)
    assert not flags[0] and not flags[-1]
    assert sum(a != b for a, b in itertools.pairwise(flags)) == 2
    assert sum(flags) * dt == pytest.approx(0.494, abs=0.03)


def test_order_and_disabled():
    m = VehicleModel(P, True)

    def run(order):
        def pick(xs):
            return tuple(xs[i] for i in order)

        return fw.solve(
            P,
            0.002,
            pick(fw.geometry(P, 0.2)),
            pick((29, 27, 22, 25)),
            pick((0.2, 0.7, 0.5, 0.8)),
            (1, 0.1, 0.4),
            0.15,
            0,
            (0, 0),
            m._axle_loads,
        )

    a, b = run(range(4)), run([1, 3, 0, 2])
    assert a.wrench == pytest.approx(b.wrench, abs=1e-9)
    assert a.transfer.normals == pytest.approx(b.transfer.normals, abs=1e-9)
    off = VehicleModel(replace(P, lateral_load_transfer=0), True)
    o = off.step(0.002, 1, 0.4)
    z = o.transfer
    assert z.nf < z.nr
    assert z.normals == (z.nf / 2,) * 2 + (z.nr / 2,) * 2


def test_profile(tmp_path):
    path = tmp_path / "transfer.json"
    save_profile(P, path, name="transfer", recommended_dynamic=True)
    assert load_profile(path) == P
    for changes in (
        {"lateral_moment_front_share": share} for share in (-1, 1.1, math.nan, math.inf)
    ):
        with pytest.raises(ValueError):
            replace(P, **changes)
    for changes in (
        {"four_wheel": 0},
        {"lateral_load_transfer": 0.1},
        {"front_track_m": 0},
    ):
        with pytest.raises(ValueError):
            replace(P, **changes)
    m = VehicleModel(P, True)
    o = m.step(0.002, 0.3, 0.2)
    before = replace(m.state)
    m.step(0, 1, 1)
    assert before == m.state
    m.reset()
    assert m.step(0.002, 0.3, 0.2) == o


def test_retry_and_rollback(monkeypatch):
    solve = fw.solve

    def retry(p, dt, *args):
        if dt > 0.0010011:
            raise fw.ContactConvergenceError("split")
        return solve(p, dt, *args)

    m = VehicleModel(P, True, vesc=HIMOTO_SIL)
    ref = VehicleModel(P, True, vesc=HIMOTO_SIL)
    for car in (m, ref):
        for _ in range(100):
            car.step(0.002, 0, 0)
    a = ref.step(0.001, 1, 0.4)
    b = ref.step(0.001001, 1, 0.4)
    monkeypatch.setattr(fw, "solve", retry)
    o = m.step(0.002001, 1, 0.4)
    assert len(o.substeps) == 2 and o.contacts == b.contacts
    assert m.vesc.time_us == ref.vesc.time_us == 202001
    assert m.state == ref.state and m.vesc.last == ref.vesc.last
    assert o.lat_accel == pytest.approx(
        (1000 * a.lat_accel + 1001 * b.lat_accel) / 2001
    )
    before = replace(m.state)

    def fail_second(p, dt, *args):
        if m.vesc.time_us > 203001:
            raise fw.ContactConvergenceError("rejected")
        return solve(p, dt, *args)

    monkeypatch.setattr(fw, "solve", fail_second)
    with pytest.raises(fw.ContactConvergenceError):
        m.step(0.002, 1, 0.4)
    assert m.state == before and m.vesc.time_us == 202001


def test_zero_height_on_bank():
    m = VehicleModel(replace(P, com_height_m=0), True, bank_deg=10)
    z = m.step(0.002, 0, 0).transfer
    assert z.fy > 0 and z.requested == 0
    assert z.normals == pytest.approx((3 * G * math.cos(math.radians(10)) / 4,) * 4)


def test_vesc_turn():
    m = VehicleModel(P, True, vesc=HIMOTO_SIL)
    for _ in range(100):
        m.step(0.002, 0, 0)
    for _ in range(250):
        o = m.step(0.002, 0.7, 0.4)
        assert o.residual <= 1e-9
        for c in o.contacts:
            assert math.hypot(c.fx, c.fy) <= c.mu * c.normal + 1e-9
    assert m.vesc.time_us == 700000
    assert o.transfer.requested > 0 and o.speed > 0
