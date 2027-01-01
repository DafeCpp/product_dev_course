"""LOS-594. Только искусственные данные вне двух паспортов."""

import copy
import hashlib
import json
import math
from dataclasses import asdict

import pytest

from reports.passport_identification import identify
from simlib.passport_run import CONTEXT, build, check_runs, smoke, validate_runs
from simlib.passports import (
    CONTACT,
    ESC,
    FACTOR,
    SIM,
    UNITS,
    balance,
    battery_resistance,
    compare,
    height,
    inputs_hash,
    inspect,
    load,
    revise,
    rolling_radius,
    validate,
)
from simlib.vesc_config import HIMOTO_SAVED, HIMOTO_SIL

H = "himoto_sct16"
F = "hsp_flying_fish_1"


def test_balance():
    assert balance([0.4, 0.4, 0.6, 0.6], 0.2, 0.17, 0.16) == pytest.approx(
        {"mass": 2, "com_a": 0.12, "com_b": 0.08, "y_cg": 0}
    )
    assert balance([0.5, 0.3, 0.7, 0.5], 0.2, 0.17, 0.16)["y_cg"] == pytest.approx(
        0.0165
    )
    for theta in (math.radians(10), math.radians(-10)):
        normal = 2 * 9.80665 * (0.08 * math.cos(theta) - 0.05 * math.sin(theta)) / 0.2
        assert height(2, 0.2, 0.08, theta, normal) == pytest.approx(0.05)
    assert rolling_radius(2.32478, 10) == pytest.approx(0.037, abs=1e-7)
    assert battery_resistance(-0.2, 4) == 0.05


def test_catalog(tmp_path):
    for name, rpm in [(H, 6000), (F, 12000)]:
        d = load(name)
        path = tmp_path / "revision.json"
        path.write_text(json.dumps(d))
        assert load(path) == d
        assert 12000 / validate(d)["pole_pairs"]["value"] == rpm
    r = validate(load(H))
    assert r["catalog_ratio"]["value"] == pytest.approx(11.079545)
    assert "gear_ratio" not in r and "wheel_radius_m" not in r
    assert r["diameter"]["value"] == 0.074 and r["legacy_diameter"]["value"] == 0.083
    assert r["legacy_ratio"]["value"] == 2.769
    assert r["drive_scale"]["value"] == r["brake_scale"]["value"] == 0


@pytest.mark.parametrize(
    "pair",
    [
        [0.2, "mm"],
        [-0.1, "m"],
        [math.nan, "m"],
        [math.inf, "m"],
        [True, "m"],
        [None, "m"],
    ],
)
def test_bad_value(pair):
    d = load(H)
    d["observations"][0]["values"]["wheelbase_L"] = pair
    with pytest.raises(ValueError):
        validate(d)


def test_schema_and_recompute():
    d = load(H)
    values = d["observations"][0]["values"]
    values.update(
        {k: [v, "kg"] for k, v in zip(("FL", "FR", "RL", "RR"), (0.4, 0.4, 0.6, 0.6))}
    )
    assert validate(d)["com_a"]["value"] == pytest.approx(0.12)
    values["FL"] = [0.5, "kg"]
    assert validate(d)["mass"]["value"] == pytest.approx(2.1)
    for name, pair in (
        ("mass", [1, "kg"]),
        ("com_a", [0.09, "m"]),
        ("unexpected", [1, "1"]),
    ):
        values[name] = pair
        with pytest.raises(ValueError):
            validate(d)
        del values[name]
    d["extends"] = "other"
    with pytest.raises(ValueError):
        validate(d)


def test_himoto():
    d = load(H)
    with pytest.raises(ValueError, match="gear_ratio"):
        build(d, "compact")
    s = build(d, "compact", allow=True)
    assert s["vesc"] == asdict(HIMOTO_SIL)
    assert s["params"]["wheelbase_L"] == 0.2
    assert set(s["overridden"]) == {"source", "drive_scale", "brake_scale"}
    assert HIMOTO_SAVED.drive_scale == HIMOTO_SAVED.brake_scale == 0
    assert (
        "gear_ratio" in s["assumptions"] and s["params"]["wheel_radius_m"] != 0.074 / 2
    )
    result = smoke(s)
    assert result["speed"] > 0
    d["observations"][1]["values"]["pinion"][0] = 19
    assert (
        validate(d)["catalog_ratio"]["value"] != s["evidence"]["catalog_ratio"]["value"]
    )
    with pytest.raises(ValueError, match="пересмотрите"):
        build(d, "compact", allow=True)
    assert smoke(json.loads(json.dumps(s))) == result
    with pytest.raises(ValueError, match="недоступна"):
        build(d, "compact", "suspension", True)
    with pytest.raises(ValueError, match="four_wheel"):
        build(load(H), "compact", "four_wheel", True)


@pytest.mark.parametrize(
    "part,name",
    [
        ("motor", "flux_wb"),
        ("pinion", "gear_ratio"),
        ("battery", "voc_v"),
        ("wheels", "wheel_radius_m"),
    ],
)
def test_revision(part, name):
    d = load(H)
    new = revise(d, "new", {part: dict(d["components"][part], id="new")})
    diff = compare(d, new)
    assert {name, "mass", "validation", "fits"} <= set(diff["review"])
    assert name not in validate(new)
    assert not new["setups"]["compact"]["assumptions"]


def test_hsp():
    original = build(load(H), "compact", allow=True)
    d = load(F)
    assert set(d["setups"]) == {"road", "drift"}
    for key in d["setups"]:
        report = inspect(d, key, "bicycle")
        assert "motor: ordered" in report["strict"]
        assert {
            "flux_wb",
            "inductance_h",
            "resistance_ohm",
            "gear_ratio",
            "wheel_radius_m",
            "battery_ohm",
            "imu_pitch_deg",
            "tire_mu",
            "drive_scale",
        } <= set(report["unknown"])
        for allow in (True, False):
            with pytest.raises(ValueError, match="motor: ordered"):
                build(d, key, allow=allow)
    assert original == build(load(H), "compact", allow=True)


def synthetic():
    # Полностью явная тестовая сборка. Не использовать как данные HSP.
    d = load(F)
    new = revise(
        d,
        "synthetic",
        {k: dict(v, state="installed") for k, v in d["components"].items()},
    )
    new["observations"] = []
    setup = new["setups"]["road"]
    setup.update(state="installed", surface="test")
    values = dict.fromkeys(
        (SIM | ESC)
        - {"front_track_m", "rear_track_m", "ackermann", "wheel_inertia_kg_m2"},
        0,
    )
    values.update(
        mass=1.8,
        wheelbase_L=0.26,
        com_a=0.13,
        com_b=0.13,
        Iz=0.02,
        servo_max_deg=20,
        servo_slew_dps=300,
        gravity_ms2=9.81,
        drive_front_share=0.5,
        wheel_radius_m=0.031,
        wheel_inertia_eq_kg_m2=0.0002,
        tire_mu=0.6,
        Caf=25,
        Car=27,
        motor_tau=0.2,
        gear_ratio=8,
        pole_pairs=1,
        resistance_ohm=0.04,
        inductance_h=0.00002,
        flux_wb=0.002,
        voc_v=12,
        battery_ohm=0.08,
        efficiency=0.8,
        modulation=0.91,
        source="vesc_pwm",
        ppm_mode="CURRENT",
        drive_scale=0.8,
        brake_scale=0.8,
        drive_a=6,
        brake_a=3,
        discharge_a=4,
        cut_start_v=10,
        cut_end_v=9,
        regen_start_v=12,
        regen_end_v=13,
        max_erpm=20000,
        direction_erpm=800,
        erpm_start=0.7,
        bench_timeout_ms=500,
        ppm_timeout_ms=300,
        min_us=1100,
        neutral_us=1510,
        max_us=1900,
        ppm_start_us=1100,
        ppm_center_us=1510,
        ppm_end_us=1900,
        safe_start=True,
        wheels_up=False,
        reversed=False,
        hw="test",
        fw="test",
        cells=3,
    )
    for obj, keys in [(new, values.keys() - CONTACT), (setup, CONTACT)]:
        obj["observations"] = [
            {
                "status": "configured",
                "date": None,
                "source": "fixture",
                "method": "synthetic",
                "uncertainty": "fixture",
                "values": {
                    k: [
                        values[k] / FACTOR[k] if FACTOR[k] != 1 else values[k],
                        UNITS[k],
                    ]
                    for k in keys
                },
            }
        ]
    return new


def test_synthetic_revision():
    d = synthetic()
    s = build(d, "road")
    assert s["vesc"]["pole_pairs"] == 1 and s["vesc"]["flux_wb"] == 0.002
    assert s["vesc"]["gear_ratio"] == 8 and s["params"]["wheel_radius_m"] == 0.031
    assert not s["assumptions"]
    with pytest.raises(ValueError, match="tire_mu"):
        build(d, "drift")
    assert load(F)["components"]["motor"]["state"] == "ordered"
    del d["observations"][0]["values"]["inductance_h"]
    with pytest.raises(ValueError, match="inductance_h"):
        build(d, "road")


def test_identification():
    r = identify()
    assert r["estimates"] == pytest.approx([0.073] * 3)
    assert r["rank"] == 1 and r["ratio"] == 375
    assert r["after"]["rmse"] < 1e-10 < r["before"]["rmse"]


def test_validation(tmp_path):
    s = build(load(H), "compact", allow=True)
    file = tmp_path / "test.csv"
    file.write_text(
        "ts_ms,throttle,steering,vbus,erpm,speed_ms\n"
        + "".join(f"{i * 10},{0 if i < 40 else 0.35},0,12,0,9\n" for i in range(60))
    )
    row = {k: s[k] for k in CONTEXT}
    row.update(
        software="fixture",
        sync="same",
        frequency_hz="100",
        reference="none",
        role="validation",
        run_id="test",
        file=file.name,
        sha256=hashlib.sha256(file.read_bytes()).hexdigest(),
    )
    for bad in (
        {"vehicle_id": F},
        {"revision": "old"},
        {"role": "train", "sha256": "other"},
        {"role": "train", "run_id": "alias"},
    ):
        with pytest.raises(ValueError):
            check_runs(s, [row, dict(row, **bad)])
    catalog = tmp_path / "runs.csv"
    catalog.write_text(",".join(row) + "\n" + ",".join(row.values()) + "\n")
    result = validate_runs(s, catalog)["results"][0]
    assert result["metrics"]["erpm"]["peak_pred"] > 0
    assert "speed_external_ms" in result["unchecked"]
    off = copy.deepcopy(s)
    off["vesc"].update(drive_scale=0, brake_scale=0)
    assert (
        validate_runs(off, catalog)["results"][0]["metrics"]["erpm"]["peak_pred"] == 0
    )


def test_four_wheel_and_stale_fit():
    d = synthetic()
    v = d["observations"][0]["values"]
    v.update(
        four_wheel=[1, "1"],
        lateral_load_transfer=[1, "1"],
        lateral_moment_front_share=[0.6, "1"],
        wheel_inertia_eq_kg_m2=[0, "kg*m2"],
        front_track_m=[0.18, "m"],
        rear_track_m=[0.18, "m"],
        wheel_inertia_kg_m2=[0.00005, "kg*m2"],
        ackermann=[1, "1"],
    )
    setup = d["setups"]["road"]
    mu = setup["observations"][0]["values"].pop("tire_mu")
    setup["observations"].append(
        {
            "status": "fitted",
            "date": None,
            "source": "fixture",
            "method": "synthetic",
            "uncertainty": "fixture",
            "values": {"tire_mu": mu},
            "runs": ["A"],
            "intervals": [[0, 1]],
            "bounds": [0.1, 0.9],
            "metrics": {"B": 0.01},
            "inputs_sha256": inputs_hash(d, "road"),
        }
    )
    params = build(d, "road", "four_wheel")["params"]
    assert params["four_wheel"] == params["lateral_load_transfer"] == 1
    assert params["lateral_moment_front_share"] == 0.6
    v["mass"][0] = 1.7
    with pytest.raises(ValueError, match="устаревшая"):
        build(d, "road", "four_wheel")


def test_surface():
    d = synthetic()
    old = build(d, "road")
    d["setups"]["road"]["surface"] = "wet"
    d["setups"]["road"]["observations"][0]["values"]["tire_mu"] = [0.4, "1"]
    wet = build(d, "road")
    assert old["vesc"] == wet["vesc"]
    assert {**old["params"], "tire_mu": 0.4} == wet["params"]


def test_cli_snapshot(tmp_path, monkeypatch, capsys):
    import sys

    from vehicle_profile import main

    path = tmp_path / "snap.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "vehicle_profile",
            "build",
            H,
            "--revision",
            "bldc-1",
            "--allow-assumptions",
            "--out",
            str(path),
        ],
    )
    main()
    first = json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):
        main()
    monkeypatch.setattr(sys, "argv", ["vehicle_profile", "replay", str(path)])
    main()
    assert json.loads(capsys.readouterr().out) == first["run"]
    body = json.loads(path.read_text())
    body["snapshot"]["vesc"]["gear_ratio"] = 3
    path.write_text(json.dumps(body))
    with pytest.raises(SystemExit):
        main()
