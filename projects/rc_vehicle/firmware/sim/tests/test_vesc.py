"""LOS-584. Векторы VESC 6.06, контрольные точки СИ и связь с LOS-583."""

import json
import math
from dataclasses import replace

import pytest

from simlib import ClosedLoopSim, SimParams, VehicleModel, find_sim_host
from simlib.foc import operating_point
from simlib.vesc import Ppm, VescDrive, decode, pulse_us
from simlib.vesc_config import HIMOTO_SAVED, HIMOTO_SIL, VescConfig

WHEELS = SimParams(mass=2, wheel_radius_m=0.04, wheel_inertia_eq_kg_m2=0.00048)
BENCH = replace(HIMOTO_SIL, source="bench")
FAST = replace(HIMOTO_SIL, ramp_pos_s=0, ramp_neg_s=0, safe_start=False)


def at(erpm, amps, config=BENCH, **kwargs):
    return operating_point(config, erpm*math.pi/(60*config.gear_ratio), amps, **kwargs)


def test_control_points():
    c = replace(BENCH, gear_ratio=8, voc_v=11.4, battery_ohm=0)
    p = operating_point(c, 62.5, 4)
    assert at(18954, 1).rpm == pytest.approx(9477)
    assert (p.motor_nm, p.wheel_nm, p.eq, p.vd, p.vq, p.shaft_w, p.copper_w,
            p.ibat*p.vbus) == pytest.approx((
        0.0116496, 0.08387712, 0.9708, -0.033996, 1.095592,
        5.8248, 0.748752, 6.573552), rel=1e-5)
    assert p.ibat == pytest.approx(0.576627, abs=1e-6)
    assert at(0, 4).shaft_w == 0
    assert at(0, 4).copper_w == pytest.approx(0.748752)
    # Pdc = 4·11,3 Вт при iq = 10 А. Находим требуемую ЭДС.
    omega = (45.2/15 - 10*0.031198)/(2*0.0009708)
    p = operating_point(BENCH, omega/18, 10)
    assert (p.ibat, p.vbus, p.battery_loss_w) == pytest.approx((4, 11.3, 0.8))


@pytest.mark.parametrize("direction", [-1, 1])
def test_four_quadrants(direction):
    regen = replace(BENCH, charge_a=2)
    for amps in (-4, 4):
        p = at(direction*20000, amps, regen)
        assert p.iq_actual == amps
        assert p.erpm * direction > 0 and p.motor_nm * amps > 0
        assert p.shaft_w * direction * amps > 0
        assert p.ibat * direction * amps > 0
        assert p.gear_loss_w >= 0 and abs(p.balance_w) < 1e-10
        ratio = 18 * (0.9 if amps*direction > 0 else 1/0.9)
        assert p.wheel_nm == pytest.approx(ratio*p.motor_nm)
        assert at(direction*20000, amps, regen, brake=True).iq_actual == -direction*4
    assert at(direction*20000, -direction*4).iq_actual == 0
    assert at(direction*100, 4, brake=True).shaft_w < 0  # потери в меди
    assert at(0, 4, brake=True).motor_nm == 0


@pytest.mark.parametrize("sign", [-1, 1])
def test_limits(sign):
    c = replace(BENCH, discharge_a=20, charge_a=5)
    assert at(40000*sign, 12*sign, c).iq_actual == pytest.approx(10*sign)
    assert at(45000*sign, 10*sign, c).iq_actual == pytest.approx(5*sign)
    assert at(51000*sign, 5*sign, c).iq_actual == 0
    assert at(51000*sign, -8*sign, c).iq_actual == pytest.approx(-5*sign)
    p = at(40000*sign, 12*sign)
    assert p.ibat == pytest.approx(5)
    assert abs(p.iq_actual) < 10
    assert set(p.limits) == {"motor_current", "discharge"}
    assert abs(at(40000*sign, 10*sign, replace(c, modulation=0.55)).duty) <= 0.55
    assert at(40000*sign, 10*sign, replace(c, modulation=0.55)).iq_actual == 0
    assert at(10000*sign, sign*5, replace(c, voc_v=9.8)).iq_actual == 0
    p = at(30000*sign, 10*sign, replace(BENCH, voc_v=10.2))
    assert p.ibat == pytest.approx(5*(p.vbus-9.9)/0.6)
    p = at(30000*sign, -4*sign, replace(c, charge_a=0.3))
    assert p.ibat == pytest.approx(-0.3)
    assert at(30000*sign, -4*sign, replace(c, voc_v=12.7)).iq_actual == 0


def test_voltage_and_energy_grid():
    for charge in (0, 1):
        for voc in (9.9, 10.1, 11.4, 12.5):
            c = replace(BENCH, max_erpm=90000, voc_v=voc, charge_a=charge, battery_ohm=0.15)
            for rpm in range(-80000, 80001, 1000):
                for iq in (-10, -2, 0, 4, 12):
                    p = at(rpm, iq, c)
                    assert -charge-1e-9 <= p.ibat <= 5+1e-9
                    assert abs(p.duty) <= c.modulation + 1e-10
                    assert abs(p.balance_w) < 1e-9
                    assert p.vbus == pytest.approx(voc - 0.15*p.ibat)
                    assert p.gear_loss_w >= -1e-12
                    assert p.ibat*p.vbus == pytest.approx(p.copper_w+p.shaft_w, abs=1e-9)


def test_profile(tmp_path):
    path = tmp_path / "drive.json"
    HIMOTO_SIL.save(path)
    assert VescConfig.load(path) == HIMOTO_SIL
    data = json.loads(path.read_text())
    data["params"]["resistance_mohm"] = data["params"].pop("resistance_ohm")
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        VescConfig.load(path)
    for bad in (dict(gear_ratio=0), dict(battery_ohm=-1), dict(inductance_h=math.nan),
                dict(pole_pairs=True), dict(neutral_us=1.5), dict(erpm_start=1),
                dict(cut_end_v=10.6), dict(brake_scale=2), dict(ppm_center_us=900)):
        with pytest.raises(ValueError):
            replace(BENCH, **bad)
    with pytest.raises(ValueError):
        VehicleModel(vesc=BENCH)
    assert at(0, 10, HIMOTO_SAVED).iq_actual == 0
    assert at(20000, -5, HIMOTO_SAVED).iq_actual == 0


def test_mapping_and_ramp():
    c = replace(FAST, min_us=900, max_us=1900, neutral_us=1500, reversed=True,
                ppm_start_us=900, ppm_end_us=1900, deadband=0.2, hyst=0.1)
    assert [pulse_us(c, x) for x in (-1, 0, 0.2, 1)] == [1900, 1500, 1500, 900]
    assert pulse_us(c, 0.6) == 1200
    assert decode(c, 1200) == pytest.approx(-4/9)
    assert decode(c, 1540) == 0
    assert decode(replace(c, curve=1), 1720) == pytest.approx(0.75)
    app = Ppm(HIMOTO_SIL)
    for _ in range(10):
        app.update(2000, 0)
    assert app.ramped == pytest.approx(0.1)
    app.update(1500, 0)
    assert app.ramped == pytest.approx(0.08)


def test_direction_hysteresis():
    app = Ppm(FAST)
    assert app.update(1000, 2000).mode == "brake"
    assert app.update(1000, 1999).mode == "wait_neutral"
    assert app.update(1500, 0).mode == "coast"
    assert app.update(1000, 3000).mode == "reverse"
    assert app.update(1000, 3001).mode == "brake"
    for _ in range(100):
        assert app.update(1000, 0).brake
    assert app.update(1000, -2500).brake
    app.update(1500, 0)
    assert app.update(1000, 0).amps == -5
    assert app.update(2000, -3000).amps == 5
    assert app.update(2000, 0).amps == 10
    assert Ppm(FAST).update(1000, -2500).mode == "reverse"
    assert Ppm(replace(FAST, ppm_mode="CURRENT")).update(1000, -3000).amps == -10
    assert Ppm(replace(FAST, ppm_mode="CURRENT_NOREV_BRAKE")).update(1000, 0).brake


@pytest.mark.parametrize("ms", [1, 2, 5])
def test_clock_and_recovery(ms):
    d = VescDrive(replace(FAST, safe_start=True))
    def run(duration, gas):
        for _ in range(duration//ms):
            d.step(ms/1000, gas, 0, 0.00048)
    run(200, 1)
    assert d.last.iq_actual == 0 and d.request.mode == "safe_start"
    run(100, 0)
    assert d.ppm.idle_count == 50
    run(10, 1)
    run(10, 0)
    assert d.last.iq_actual == 10
    d.ppm_connected = False
    run(180, 0)
    assert d.last.iq_actual == 10
    run(20, 0)
    assert d.request.mode == "timeout" and not d.last.iq_actual
    d.ppm_connected = True
    run(20, 1)
    assert d.request.mode == "safe_start"
    run(100, 0)
    run(20, 1)
    assert d.last.iq_actual == 10


def test_bench_timeout_fault_and_values():
    d = VescDrive(BENCH)
    with pytest.raises(ValueError):
        VescDrive(FAST).command(1)
    with pytest.raises(ValueError):
        d.step(0.002, 0.5, 0, 0.00048)
    d.command(-4)
    d.step(0.5, 0, -10, 0.00048)
    d.command(-2)
    d.step(0.5, 0, -10, 0.00048)
    values = d.read_values()
    assert values["motor_ca"] == 300
    assert values["input_ca"] > 0 and values["erpm"] < 0 and values["duty_milli"] < 0
    with pytest.raises(ValueError):
        d.read_values()
    d.step(0.5, 0, -10, 0.00048)
    assert d.last.iq_actual == -2
    d.step(0.001, 0, -10, 0.00048)
    assert d.request.mode == "timeout" and not d.last.iq_actual
    d.set_fault(True)
    d.command(4)
    d.step(0.002, 0, 0, 0.00048)
    assert d.request.mode == "fault"
    d.set_fault(False)
    assert d.step(0.002, 0, 0, 0.00048) == 0
    d.command(4)
    assert d.step(0.002, 0, 0, 0.00048) > 0


def test_wheels_up_and_legacy_isolation():
    c = replace(BENCH, wheels_up=True, damping_ns_m=0)
    for p in (WHEELS, replace(WHEELS, motor_tau=0, drag_coeff=100, max_accel=0)):
        m = VehicleModel(p, vesc=c)
        m.vesc.command(4)
        out = m.step(0.002, 0, 0)
        assert out.speed == out.long_accel == 0
        assert out.wheel_speed == pytest.approx(0.002*0.04*0.0116496*18*0.9/0.00048)
        assert m.vesc.last.eq == 0
        m.step(0.002, 0, 0)
        assert m.vesc.last.eq > 0
        m.vesc.command(5, brake=True)
        for _ in range(30):
            assert m.step(0.005, 0, 0).wheel_speed >= -1e-10


def launch(mu, ms):
    m = VehicleModel(replace(WHEELS, tire_mu=mu), dynamic=True, vesc=HIMOTO_SIL)
    peak = energy = 0
    for t in range(0, 4000, ms):
        out = m.step(ms/1000, float(t >= 200), 0)
        peak = max(peak, out.slip_ratio)
        energy += m.vesc.last.ibat * 11.5 * ms/1000
        assert math.isfinite(out.wheel_speed)
    return peak, out.speed, out.slip_ratio, energy


@pytest.mark.parametrize("mu", [0.4, 0.9])
def test_launch_convergence(mu):
    ref = launch(mu, 1)
    assert (ref[0] > 0.4 if mu < 0.5 else ref[0] == 0)
    assert ref[2] == 0
    assert launch(mu, 2) == launch(mu, 2)
    for ms in (2, 5):
        peak, speed, _, energy = launch(mu, ms)
        assert peak == pytest.approx(ref[0], abs=0.02)
        assert speed == pytest.approx(ref[1], abs=0.02)
        assert energy == pytest.approx(ref[3], rel=0.01)


@pytest.mark.skipif(not find_sim_host(), reason="sim_host не собран")
def test_closed_loop_uses_applied_command():
    with ClosedLoopSim(find_sim_host(), params=WHEELS, vesc=HIMOTO_SIL,
                       drive_mode="kids", sensor_noise=False) as sim:
        sim.wait_boot_calibration()
        for i in range(600):
            row = sim.step(2, 1, 0)
            if sim.model.vesc.time_us % 20000 == 2000:
                assert sim.model.vesc.pulse == pulse_us(HIMOTO_SIL, row["throttle"])
        assert sim.model.state.v > 0
        assert sim.model.vesc.pulse < 2000


def test_saturation_recovery_and_timeout_brake():
    d = VescDrive(replace(BENCH, charge_a=2, bench_timeout_brake_a=2))
    d.command(10)
    d.step(0.002, 0, 170, 0.00048)
    assert d.last.iq_actual == 0 and "erpm" in d.last.limits
    d.step(0.998, 0, 10, 0.00048)
    assert d.last.iq_actual == 10
    assert d.step(0.002, 0, 10, 0.00048) < 0
    assert d.request.mode == "timeout"
    d.command(1)
    assert d.step(0.002, 0, 10, 0.00048) > 0


@pytest.mark.parametrize("ms", [1, 2, 5])
def test_brake_neutral_reverse(ms):
    def maneuver(neutral):
        m = VehicleModel(WHEELS, vesc=replace(HIMOTO_SIL, charge_a=2))
        states = {}
        for t in range(0, 6500, ms):
            gas = 0 if t < 200 else 0.6 if t < 2200 else -0.5
            if neutral and 5000 <= t < 5500:
                gas = 0
            out = m.step(ms/1000, gas, 0)
            mode = m.vesc.request.mode
            states.setdefault(mode, t)
            if t < 5500 or not neutral:
                assert out.speed >= -1e-10
            if mode in ("brake", "wait_neutral"):
                assert m.vesc.last.shaft_w <= 1e-12
        return states, out.speed

    modes, speed = maneuver(True)
    # 6 шагов по 0,02 до смены рампы, затем 46 по 0,01 до смены знака.
    assert modes["forward"] == 200 and modes["brake"] == 2302 // ms * ms
    assert modes["brake"] < modes["wait_neutral"] < 5000
    assert modes["reverse"] == 5500 and speed < -0.5
    held, speed = maneuver(False)
    assert "reverse" not in held and abs(speed) < 1e-8


def test_partial_modulation_and_power():
    c = replace(BENCH, modulation=0.4, battery_ohm=0)
    p = at(24000, 10, c)
    assert 0 < p.iq_actual < 10 and p.duty == pytest.approx(0.4)
    p = at(30000, 10, replace(BENCH, power_w=20))
    assert p.ibat*p.vbus == pytest.approx(20)


def test_values_sign_and_scale():
    d = VescDrive(replace(BENCH, charge_a=2))
    d.command(3, brake=True)
    d.step(0.002, 0, -30, 0.00048)
    values = d.read_values()
    assert values["iq_ca"] == 300 and values["motor_ca"] == -300
    assert values["input_ca"] < 0
    assert values["voltage_dv"] == int(d.last.vbus * 10)


def test_ppm_reports_derating_before_current_loop():
    d = VescDrive(FAST)
    omega = 45000 * math.pi / (30 * FAST.gear_ratio * FAST.pole_pairs)
    d.step(0.002, 0.5, omega, 0.00048)
    assert d.last.iq_requested == pytest.approx(decode(FAST, 1750) * 5)
    assert "erpm" in d.last.limits


@pytest.mark.parametrize("brake_scale", [0, 1])
def test_norev_launch_from_rest(brake_scale):
    c = replace(FAST, ppm_mode="CURRENT_NOREV_BRAKE", brake_scale=brake_scale)
    car = VehicleModel(WHEELS, vesc=c)
    out = car.step(0.002, 1, 0)
    assert car.vesc.last.iq_requested == 10
    assert out.speed > 0
    assert Ppm(c).update(2000, -1).amps == 5 * brake_scale
