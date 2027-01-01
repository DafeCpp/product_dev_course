"""Детерминированный прогон и проверка применённых команд без подмены VESC."""

import copy
import csv
import hashlib
from pathlib import Path

import numpy as np
from scipy.signal import correlate, correlation_lags

from .passports import ESC, SIM, UNITS, digest, exact, records_for, resolve
from .sim_params import SimParams
from .vehicle_model import VehicleModel
from .vesc_config import VescConfig

CHANNELS = (
    "yaw_rate_dps",
    "ax_ms2",
    "ay_ms2",
    "speed_external_ms",
    "erpm",
    "vbus",
    "iq_actual",
    "ibat",
)
CONTEXT = ("vehicle_id", "revision", "tires", "surface", "battery", "source")


def code_hash():
    return digest(
        {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in Path(__file__).parent.glob("*.py")
        }
    )


def model_for(snapshot: dict) -> VehicleModel:
    exact(snapshot["params"], SIM)
    exact(snapshot["vesc"], ESC)
    return VehicleModel(
        SimParams(**snapshot["params"]),
        dynamic=snapshot["dynamic"],
        vesc=VescConfig(**snapshot["vesc"]),
    )


def build(doc: dict, key: str, model: str = "bicycle", allow: bool = False) -> dict:
    records, values, reasons = resolve(doc, key, model, allow)
    if reasons:
        raise ValueError(", ".join(reasons))
    setup = doc["setups"][key]
    base = records_for(doc, key)
    assumptions = sorted(k for k, r in records.items() if r["status"] == "assumed")
    snapshot = {
        "schema": "rc-run-1",
        "passport_sha256": digest(doc),
        "code_sha256": code_hash(),
        "vehicle_id": doc["vehicle_id"],
        "revision": doc["revision"],
        "setup": key,
        "model": model,
        "mode": "experimental" if allow else "strict",
        "components": doc["components"],
        "tires": setup["tires"],
        "surface": setup["surface"],
        "battery": doc["components"]["battery"]["id"],
        "source": values["source"],
        "seed": 0,
        "dynamic": True,
        "replay": "python vehicle_profile.py replay <snapshot.json>",
        "dt": 0.0005,
        "commands": [[800, 0, 0], [1000, 0.35, 0.1], [400, 0, 0]],
        "temperature_K": None,
        "soc": None,
        "direction": "forward",
        "params": {k: values[k] for k in SIM},
        "vesc": {k: values[k] for k in ESC},
        "evidence": base,
        "effective": records,
        "assumptions": assumptions,
        "overridden": {k: base[k] for k in assumptions if k in base},
        "unknown": sorted(UNITS.keys() - base.keys()),
        "unmeasured": sorted(
            k for k in SIM | ESC if k not in base or base[k]["status"] == "catalog"
        ),
    }
    model_for(snapshot)
    return copy.deepcopy(snapshot)


def smoke(snapshot: dict) -> dict:
    m = model_for(snapshot)
    for count, gas, steer in snapshot["commands"]:
        for _ in range(count):
            m.step(snapshot["dt"], gas, steer)
    return {
        "x": m.state.x,
        "y": m.state.y,
        "speed": m.state.v,
        "erpm": m.vesc.last.erpm,
    }


def check_runs(snapshot, runs):
    fitted_runs = {
        run for r in snapshot["effective"].values() for run in r.get("runs", [])
    }
    seen = set()
    hashes = set()
    for row in runs:
        if not all(
            row.get(k)
            for k in ("software", "sync", "frequency_hz", "reference", "file")
        ):
            raise ValueError("Неполная карточка заезда")
        if any(row[k] != snapshot[k] for k in CONTEXT):
            raise ValueError(f"Другая сборка или условия: {row['run_id']}")
        if (
            row["role"] not in ("train", "validation")
            or (row["role"] == "validation" and row["run_id"] in fitted_runs)
            or not row["run_id"]
            or not row["sha256"]
            or row["run_id"] in seen
            or row["sha256"] in hashes
        ):
            raise ValueError("Повтор заезда или неверная роль")
        seen.add(row["run_id"])
        hashes.add(row["sha256"])


def scores(pred, actual, time):
    delta = pred - actual
    lag = None
    if np.ptp(pred) and np.ptp(actual):
        lags = correlation_lags(len(pred), len(actual))
        best = correlate(pred - pred.mean(), actual - actual.mean()).argmax()
        lag = float(lags[best] * np.median(np.diff(time)))
    return {
        "rmse": float(np.sqrt(np.mean(delta**2))),
        "mae": float(abs(delta).mean()),
        "bias": float(delta.mean()),
        "peak_error": float(abs(delta).max()),
        "peak_actual": float(abs(actual).max()),
        "peak_pred": float(abs(pred).max()),
        "lag_s": lag,
    }


def validate_runs(snapshot: dict, catalog: str | Path) -> dict:
    """CSV в осях корпуса после синхронизации, удержание команды до следующей метки."""
    with Path(catalog).open() as f:
        runs = list(csv.DictReader(f))
    check_runs(snapshot, runs)
    results = []
    for row in runs:
        path = Path(catalog).parent / row["file"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError(f"Изменён файл {path}")
        if row["role"] != "validation":
            continue
        with path.open() as f:
            reader = csv.DictReader(f)
            channels = [k for k in CHANNELS if k in reader.fieldnames]
            if not channels or (
                "speed_external_ms" in channels
                and row["reference"].strip().lower()
                in ("", "none", "ekf", "speed_ms", "unknown")
            ):
                raise ValueError("Нет проверяемых каналов или независимого эталона")
            data = np.array(
                [
                    [float(r[k]) for k in ("ts_ms", "throttle", "steering", *channels)]
                    for r in reader
                ]
            )
        if (
            len(data) < 3
            or not np.isfinite(data).all()
            or np.max(abs(data[:, 1:3])) > 1
        ):
            raise ValueError("Некорректная телеметрия")
        time = (data[:, 0] - data[0, 0]) / 1000
        dt = snapshot["dt"]
        ticks = np.rint(time / dt).astype(int)
        if (
            np.any(np.diff(ticks) <= 0)
            or np.any(np.diff(time) > 0.100001)
            or not np.allclose(time, ticks * dt, rtol=0, atol=1e-8)
        ):
            raise ValueError("Пропуск или неверная временная сетка")
        m = model_for(snapshot)
        predictions = []
        for i, count in enumerate(np.diff(ticks)):
            for _ in range(count):
                out = m.step(dt, *data[i, 1:3])
            point = m.vesc.last
            predictions.append(
                [
                    np.degrees(out.yaw_rate),
                    out.long_accel,
                    out.lat_accel,
                    np.hypot(m.state.v, m.state.vy),
                    point.erpm,
                    point.vbus,
                    point.iq_actual,
                    point.ibat,
                ]
            )
        pred = np.array(predictions)
        metrics = {
            k: scores(pred[:, CHANNELS.index(k)], data[1:, j + 3], time[1:])
            for j, k in enumerate(channels)
        }
        results.append(
            {
                "run": row,
                "metrics": metrics,
                "unchecked": sorted(set(CHANNELS) - set(channels)),
            }
        )
    if not results:
        raise ValueError("Нет отложенных заездов")
    return {
        "snapshot_sha256": digest(snapshot),
        "context": {k: snapshot[k] for k in (*CONTEXT, "setup", "model", "mode", "dt")},
        "results": results,
    }
