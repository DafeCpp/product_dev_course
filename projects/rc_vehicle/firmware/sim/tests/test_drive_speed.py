"""LOS-596. Frozen synthetic inputs, UDP compatibility and deployment guards."""

import runpy
import struct
from pathlib import Path

import pytest

from drive_speed_profile import header
from reports.drive_speed import SLIP, compare
from simlib import find_sim_host
from simlib.passports import load


@pytest.mark.skipif(not find_sim_host(), reason="sim_host unavailable")
def test_rotor_replay():
    report, (rmse, check) = compare(find_sim_host())
    assert rmse[2] < 0.8 * rmse[0]
    assert check[2] < 0.8 * check[0]
    by_case = {(r["case"], r["mode"]): r for r in report}
    for case in SLIP:
        baseline = by_case[case, "off"]
        fused = by_case[case, "fused"]
        assert fused["p95"] <= baseline["p95"] + 0.1
        assert "slip=" in fused["fractions"]
    assert 0 < by_case["loss", "fused"]["recovery_ms"] < 200
    assert by_case["reverse", "fused"]["rmse"] < 0.1


@pytest.mark.parametrize("vehicle", ["himoto_sct16", "hsp_flying_fish_1"])
def test_profile_cannot_promote_catalog_or_sil(vehicle):
    doc = load(vehicle)
    shadow = header(doc, "shadow", -1, "fixture")
    assert "SpeedMode::Shadow" in shadow and "0.0f, 0.0f, -1, false" in shadow
    with pytest.raises(ValueError):
        header(doc, "fused", 1, "fixture")
    with pytest.raises(ValueError):
        header(doc, "shadow", 0, "fixture")
    with pytest.raises(ValueError):
        header(doc, "shadow", 1, 'forged"')


def test_udp_v2_v3():
    udp = runpy.run_path(
        str(Path(__file__).resolve().parents[3] / "tools/udp_telem.py")
    )
    for ver, size in [(2, 160), (3, 224)]:
        data = bytearray(struct.pack("<2sBI", b"RT", ver, 127) + bytes(size))
        struct.pack_into("<f", data, 7 + 132, -655)
        if ver == 3:
            struct.pack_into("<I", data, 7 + 160, 2**32 - 1)
            struct.pack_into("<f", data, 7 + 176, -1.5)
            data[7 + 222] = 8
        seq, values = udp["decode_packet"](data)
        assert seq == 127
        frame = dict(zip(udp["FIELD_NAMES"], values, strict=True))
        assert frame["esc_erpm"] == -655
        assert frame["esc_seq"] == (2**32 - 1 if ver == 3 else None)
        assert frame["v_drive"] == (-1.5 if ver == 3 else None)
        assert frame["speed_reason"] == (8 if ver == 3 else None)
        assert udp["decode_packet"](data[:-1]) is None


def test_measured_revision_is_explicit():
    doc = load("hsp_flying_fish_1")
    doc["revision"] = "fixture"
    for component in doc["components"].values():
        component["state"] = "installed"
    group = doc["observations"][0]
    group["status"] = "measured"
    group["values"] = {
        "pole_pairs": [1, "1"],
        "gear_ratio": [8, "1"],
        "wheel_radius_m": [0.034, "m"],
    }
    text = header(doc, "fused", 1, "synthetic-only")
    assert "SpeedMode::Fused" in text
    assert "1, 8.0f, 0.034f, 1, true" in text


def test_shadow_noise_counts_rejected_frames_once_and_skips_video_gaps():
    from reports.drive_speed_noise import residuals

    ref = [{"ts_ms": t, "vx_ref": t / 100} for t in (0, 100, 400)]
    frame = {
        "speed_mode": 1,
        "esc_valid": 1,
        "esc_fault": 0,
        "speed_reason": 7,
        "speed_R": 0.1,
        "esc_rx_ms": 60,
        "esc_seq": 1,
        "esc_erpm": 1200,
        "v_drive": 0.6,
    }
    log = [
        frame,
        frame,
        dict(frame, esc_rx_ms=80, esc_seq=2, v_drive=1.0),
        dict(frame, esc_rx_ms=250, esc_seq=3),
    ]
    (result,) = residuals(log, ref, 10)
    assert result[:3] == (1, 1000, 2)
    assert result[3] == pytest.approx(0.2)
    assert result[4] == pytest.approx(0.02**0.5)
    with pytest.raises(ValueError):
        list(residuals([dict(frame, speed_reason=6)], ref, 10))
