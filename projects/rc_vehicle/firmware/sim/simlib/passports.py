"""Паспорта физических экземпляров. Все ревизии автономны, без extends и кеша."""

import copy
import hashlib
import json
import math
from dataclasses import fields
from datetime import date
from pathlib import Path

from .sim_params import SHAFT_FIELDS, SUSPENSION_FIELDS, SimParams
from .vesc_config import VescConfig

CATALOG = Path(__file__).parent / "data" / "vehicles"
# Schema 1 passports cover bicycle and quasi-static four_wheel only.
SIM = {f.name for f in fields(SimParams)} - SUSPENSION_FIELDS - SHAFT_FIELDS
ESC = {f.name for f in fields(VescConfig)}
CONTACT = {"Caf", "Car", "tire_mu", "tire_shape_c"}
CORNERS = ("FL", "FR", "RL", "RR")
TEETH = ("pinion", "spur", "bevel", "ring")
COMPONENTS = {"motor", "esc", "battery", "pinion", "imu", "wheels"}
STATES = {"planned", "ordered", "available", "installed", "calibrated"}

# В паспорте СИ. Множитель переводит в единицы интерфейса SimParams/VescConfig.
UNITS = {}
FACTOR = {}


def register(unit, names, factor=1):
    for name in names.split():
        UNITS[name] = unit
        FACTOR[name] = factor


register("1", "lateral_load_transfer lateral_moment_front_share")
register("kg", "mass FL FR RL RR wheel_mass battery_mass unsprung_mass")
register(
    "m",
    "wheelbase_L com_a com_b y_cg com_height_m front_track_m rear_track_m "
    "wheel_radius_m diameter width imu_offset_x_m imu_offset_y_m imu_z "
    "battery_x battery_y battery_z bump rebound sag legacy_diameter",
)
register("kg*m2", "Iz Ixx_s Iyy_s wheel_inertia_eq_kg_m2 wheel_inertia_kg_m2")
register("N/rad", "Caf Car")
register("N/m", "spring tire_vertical")
register("N*s/m", "damper damping_ns_m")
register("rad", "left_angle right_angle backlash asymmetry imu_yaw")
register("rad", "servo_max_deg imu_pitch_deg imu_roll_deg", 180 / math.pi)
register(
    "rad/s",
    "servo_slew_dps gyro_bias_dps road_roll_rate_sigma_0_dps road_pitch_rate_sigma_0_dps",
    180 / math.pi,
)
register(
    "rad/m", "road_roll_rate_sigma_per_ms road_pitch_rate_sigma_per_ms", 180 / math.pi
)
register("rad/s", "max_erpm direction_erpm", 30 / math.pi)
register("rad/(s*V)", "kv")
register("m/s2", "max_accel gravity_ms2 accel_bias accel_noise")
register("m/s2", "road_ax_sigma_0_g road_ay_sigma_0_g road_az_sigma_0_g", 1 / 9.80665)
register(
    "1/s", "road_ax_sigma_per_ms road_ay_sigma_per_ms road_az_sigma_per_ms", 1 / 9.80665
)
register("1/s", "drag_coeff")
register("T", "mag_field_mga", 1e7)
register("Hz", "road_roll_frequency_hz road_pitch_frequency_hz")
register("s", "motor_tau servo_delay steering_neutral ramp_pos_s ramp_neg_s")
register("s", "bench_timeout_ms ppm_timeout_ms", 1000)
register("s", "min_us neutral_us max_us ppm_start_us ppm_center_us ppm_end_us", 1e6)
register(
    "A",
    "drive_a brake_a discharge_a charge_a bench_timeout_brake_a ppm_timeout_brake_a",
)
register("V", "voc_v cut_start_v cut_end_v regen_start_v regen_end_v")
register("ohm", "resistance_ohm battery_ohm")
register("H", "inductance_h")
register("Wb", "flux_wb")
register("W", "power_w")
register("bool", "safe_start reversed wheels_up")
register(
    "text",
    "source ppm_mode differential reference material wear steering_map imu_calibration hw fw",
)
register(
    "1",
    "pinion spur bevel ring cells legacy_ratio gear_ratio pole_pairs "
    "tire_shape_c tire_mu drive_front_share motor_deadzone road_attitude_damping "
    "four_wheel ackermann drive_scale brake_scale erpm_start efficiency modulation "
    "deadband hyst curve brake_curve",
)
POSITIVE = set(
    [
        "mass",
        "wheelbase_L",
        "com_a",
        "com_b",
        "Iz",
        "Ixx_s",
        "Iyy_s",
        "wheel_radius_m",
        "diameter",
        "width",
        "wheel_mass",
        "battery_mass",
        "unsprung_mass",
        "spring",
        "tire_vertical",
        "gear_ratio",
        "pole_pairs",
        "kv",
        "cells",
        "resistance_ohm",
        "inductance_h",
        "flux_wb",
        "voc_v",
        "gravity_ms2",
        "servo_slew_dps",
        "servo_max_deg",
        "legacy_diameter",
        "legacy_ratio",
    ]
    + list(CORNERS + TEETH)
)
SIGNED = {
    "imu_pitch_deg",
    "imu_roll_deg",
    "imu_yaw",
    "imu_z",
    "imu_offset_x_m",
    "imu_offset_y_m",
    "battery_x",
    "battery_y",
    "battery_z",
    "y_cg",
    "gyro_bias_dps",
    "accel_bias",
    "curve",
    "brake_curve",
    "left_angle",
    "right_angle",
    "asymmetry",
}


SECTIONS = {
    "chassis": "mass FL FR RL RR wheelbase_L com_a com_b y_cg Iz com_height_m front_track_m rear_track_m",
    "steering": "servo_max_deg servo_slew_dps steering_map steering_neutral left_angle right_angle backlash asymmetry servo_delay ackermann",
    "wheels": "wheel_radius_m wheel_inertia_kg_m2 diameter width wheel_mass material wear legacy_diameter",
    "contact": "Caf Car tire_mu tire_shape_c",
    "drivetrain": "pinion spur bevel ring gear_ratio legacy_ratio drive_front_share differential efficiency wheel_inertia_eq_kg_m2 reference damping_ns_m",
    "suspension": "Ixx_s Iyy_s unsprung_mass spring damper bump rebound sag tire_vertical",
    "battery": "battery_mass battery_x battery_y battery_z cells voc_v battery_ohm",
    "imu": "imu_offset_x_m imu_offset_y_m imu_z imu_pitch_deg imu_roll_deg imu_yaw imu_calibration gyro_bias_dps accel_bias accel_noise",
    "motor": "pole_pairs resistance_ohm inductance_h flux_wb kv",
}
SECTIONS = {k: set(v.split()) for k, v in SECTIONS.items()}
SECTIONS["esc"] = (ESC | {"hw", "fw"}) - set.union(*SECTIONS.values())
SECTIONS["scenario"] = UNITS.keys() - set.union(*SECTIONS.values())


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def exact(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys):
        raise ValueError(
            f"Ожидаются поля {sorted(keys)}, получены {list(obj) if isinstance(obj, dict) else obj}"
        )


def labels(*values):
    if any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError("Нужны непустые строки")


def number(v):
    return type(v) in (float, int) and math.isfinite(v)


def native(name, pair):
    value, unit = pair
    if unit != UNITS[name]:
        raise ValueError(f"{name}: ожидается {UNITS[name]}")
    if unit == "text":
        labels(value)
    elif unit == "bool":
        if type(value) is not bool:
            raise ValueError(name)
    else:
        if (
            not number(value)
            or (name in POSITIVE and value <= 0)
            or (name not in SIGNED and value < 0)
        ):
            raise ValueError(name)
        value *= FACTOR[name]
        if name in (*TEETH, "cells", "pole_pairs") or FACTOR[name] in (1000, 1e6):
            if not math.isclose(value, round(value), abs_tol=1e-10):
                raise ValueError(name)
            value = round(value)
        if name in (
            "four_wheel",
            "ackermann",
            "lateral_load_transfer",
        ) and value not in (0, 1):
            raise ValueError(name)
        if (
            name
            in {
                "drive_front_share",
                "drive_scale",
                "brake_scale",
                "efficiency",
                "lateral_moment_front_share",
            }
            and value > 1
        ):
            raise ValueError(name)
    return value


def observations(groups, allowed, override=False):
    result = {}
    if not isinstance(groups, list):
        raise TypeError("Ожидается список групп")
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("status"), str):
            raise TypeError("Нет статуса источника")
        keys = ["status", "source", "date", "method", "uncertainty", "values"]
        status = group["status"]
        if status == "fitted":
            keys += ["runs", "intervals", "bounds", "metrics", "inputs_sha256"]
            if not all(group.get(k) for k in keys[-5:]):
                raise ValueError("Нет данных подгонки")
            runs = group["runs"]
            if not isinstance(runs, list) or not isinstance(group["metrics"], dict):
                raise ValueError("Нужны заезды обучения и метрики проверки")
            labels(*runs, *group["metrics"], group["inputs_sha256"])
            if set(runs).intersection(group["metrics"]) or len(set(runs)) != len(runs):
                raise ValueError("Повтор заезда обучения")
            if len(group["intervals"]) != len(runs):
                raise ValueError("Нужен интервал каждого заезда")
            for interval in [group["bounds"], *group["intervals"]]:
                if (
                    not isinstance(interval, list)
                    or len(interval) != 2
                    or not all(map(number, interval))
                    or interval[0] >= interval[1]
                ):
                    raise ValueError("Неверные границы подгонки")
        exact(group, keys)
        if status not in (
            {"assumed"} if override else {"catalog", "configured", "measured", "fitted"}
        ):
            raise ValueError(status)
        labels(group["source"], group["method"])
        error = group["uncertainty"]
        if not number(error) or error <= 0:
            labels(error)
        if group["date"] is not None:
            date.fromisoformat(group["date"])
        if not isinstance(group["values"], dict) or not group["values"]:
            raise ValueError("Пустая группа значений")
        for name, pair in group["values"].items():
            if (
                name not in allowed
                or name in result
                or not isinstance(pair, list)
                or len(pair) != 2
            ):
                raise ValueError(f"Неизвестное или повторное поле {name}")
            native(name, pair)
            if status == "fitted" and (
                not number(pair[0])
                or not group["bounds"][0] <= pair[0] <= group["bounds"][1]
            ):
                raise ValueError("Оценка вне диапазона")
            if name in ("front_track_m", "rear_track_m") and pair[0] == 0:
                raise ValueError(name)
            result[name] = {k: v for k, v in group.items() if k != "values"}
            result[name].update(value=pair[0], unit=pair[1])
    return result


def balance(corners, length, front, rear):
    fl, fr, rl, rr = corners
    m = sum(corners)
    return {
        "mass": m,
        "com_a": length * (rl + rr) / m,
        "com_b": length * (fl + fr) / m,
        "y_cg": (front * (fl - fr) + rear * (rl - rr)) / (2 * m),
    }


def height(m, length, b, angle, normal_front, g=9.80665):
    return (m * g * b * math.cos(angle) - length * normal_front) / (
        m * g * math.sin(angle)
    )


def rolling_radius(distance, turns):
    return distance / (2 * math.pi * turns)


def battery_resistance(delta_v, delta_i):
    return -delta_v / delta_i


def derive(records):
    v = {k: r["value"] for k, r in records.items()}

    def add(name, value, inputs, formula):
        if name in v and not math.isclose(v[name], value, abs_tol=1e-9):
            raise ValueError(f"Противоречие {name} и {inputs}")
        records.setdefault(
            name,
            {
                "value": value,
                "unit": UNITS.get(name, "1"),
                "status": "derived",
                "source": list(inputs),
                "method": formula,
                "date": None,
                "uncertainty": "Распространение погрешностей не оценено",
            },
        )

    if all(k in v for k in TEETH):
        add(
            "catalog_ratio",
            v["spur"] * v["ring"] / (v["pinion"] * v["bevel"]),
            TEETH,
            "spur/pinion * ring/bevel",
        )
    if all(k in v for k in CORNERS):
        inputs = (*CORNERS, "wheelbase_L")
        add("mass", sum(v[k] for k in CORNERS), CORNERS, "FL+FR+RL+RR")
        if "wheelbase_L" in v:
            data = balance(
                [v[k] for k in CORNERS],
                v["wheelbase_L"],
                v.get("front_track_m", 0),
                v.get("rear_track_m", 0),
            )
            add("com_a", data["com_a"], inputs, "L*(RL+RR)/m")
            add("com_b", data["com_b"], inputs, "L*(FL+FR)/m")
            if {"front_track_m", "rear_track_m"} <= v.keys():
                add(
                    "y_cg",
                    data["y_cg"],
                    (*CORNERS, "front_track_m", "rear_track_m"),
                    "(tf*(FL-FR)+tr*(RL-RR))/(2*m)",
                )
    if {"com_a", "com_b", "wheelbase_L"} <= records.keys() and not math.isclose(
        records["com_a"]["value"] + records["com_b"]["value"], v["wheelbase_L"]
    ):
        raise ValueError("a+b != L")


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Повторный ключ JSON")
    return data


def load(name: str | Path) -> dict:
    path = (
        CATALOG / f"{name}.json"
        if name in ("himoto_sct16", "hsp_flying_fish_1")
        else Path(name)
    )
    doc = json.loads(path.read_text(), object_pairs_hook=unique)
    validate(doc)
    return doc


def validate(doc: dict) -> dict:
    digest(doc)
    exact(
        doc,
        [
            "schema",
            "vehicle_id",
            "model",
            "scale",
            "revision",
            "state",
            "date",
            "source",
            "components",
            "observations",
            "setups",
        ],
    )
    if (
        doc["schema"] != "rc-passport-1"
        or type(doc["scale"]) is not int
        or doc["scale"] <= 0
    ):
        raise ValueError("schema / scale")
    labels(*(doc[k] for k in ("vehicle_id", "model", "revision", "state", "source")))
    if doc["date"] is not None:
        date.fromisoformat(doc["date"])
    exact(doc["components"], COMPONENTS)
    for c in doc["components"].values():
        exact(c, ("id", "state", "description"))
        labels(c["id"], c["description"])
        if c["state"] not in STATES:
            raise ValueError(c["state"])
    records = observations(doc["observations"], UNITS.keys() - CONTACT)
    derive(records)
    if not isinstance(doc["setups"], dict) or not doc["setups"]:
        raise ValueError("Нет комплектов шин")
    for key, setup in doc["setups"].items():
        exact(
            setup, ("tires", "state", "surface", "observations", "assumptions", "basis")
        )
        labels(key, setup["tires"], setup["surface"])
        if setup["state"] not in STATES:
            raise ValueError(key)
        if setup["basis"] is not None:
            labels(setup["basis"])
        observations(setup["observations"], CONTACT)
        observations(setup["assumptions"], SIM | ESC, True)
    return records


def inputs_hash(doc: dict, key: str) -> str:
    """Фиксирует исходные измерения до подгонки и применения сценария."""
    setup = doc["setups"][key]
    groups = doc["observations"] + setup["observations"]
    return digest(
        [
            doc["vehicle_id"],
            doc["revision"],
            doc["components"],
            setup["tires"],
            setup["surface"],
            [g for g in groups if g["status"] != "fitted"],
        ]
    )


def records_for(doc, key):
    base = validate(doc)
    setup = doc["setups"][key]
    base.update(observations(setup["observations"], CONTACT))
    return base


def resolve(
    doc: dict, key: str, model: str, allow: bool = False
) -> tuple[dict, dict, list[str]]:
    if model not in ("bicycle", "four_wheel"):
        raise ValueError(f"Модель {model} недоступна")
    records = records_for(doc, key)
    setup = doc["setups"][key]
    reasons = []
    for part in ("motor", "esc", "battery", "pinion", "wheels"):
        state = doc["components"][part]["state"]
        if state not in ("installed", "calibrated"):
            reasons.append(f"{part}: {state}")
    if setup["state"] not in ("installed", "calibrated"):
        reasons.append(f"tires: {setup['state']}")
    if setup["surface"] == "unknown":
        reasons.append("surface: unknown")
    if allow and setup["assumptions"]:
        if inputs_hash(doc, key) != setup["basis"]:
            reasons.append("Изменилась сборка, пересмотрите допущения")
        records.update(observations(setup["assumptions"], SIM | ESC, True))
    inactive = (
        {"wheel_inertia_eq_kg_m2"}
        if model == "four_wheel"
        else {"front_track_m", "rear_track_m", "wheel_inertia_kg_m2", "ackermann"}
    )
    if model == "bicycle":
        inactive.update(("lateral_load_transfer", "lateral_moment_front_share"))
    # Нули для выключенных входов не являются физическими замерами.
    for name in inactive - records.keys():
        records[name] = {
            "value": 0,
            "unit": UNITS[name],
            "status": "inactive",
            "source": model,
            "method": "Отключено моделью",
            "date": None,
            "uncertainty": "Не применяется",
        }
    values = {}
    for name in sorted(SIM | ESC):
        r = records.get(name)
        if not r:
            reasons.append(f"{name}: unknown")
            continue
        if r["status"] == "fitted" and r["inputs_sha256"] != inputs_hash(doc, key):
            reasons.append(f"{name}: устаревшая подгонка")
        if not allow and (
            r["status"] == "catalog"
            or (
                r["status"] == "derived"
                and any(records[k]["status"] == "catalog" for k in r["source"])
            )
        ):
            reasons.append(f"{name}: только каталог")
        values[name] = native(name, [r["value"], r["unit"]])
    for part in ("hw", "fw", "cells"):
        if part not in records:
            reasons.append(f"{part}: unknown")
    if model == "four_wheel" and not values.get("wheel_inertia_kg_m2"):
        reasons.append("Нужна положительная инерция одного колеса")
    if model == "bicycle" and not values.get("wheel_inertia_eq_kg_m2"):
        reasons.append("Для VESC нужна положительная приведённая инерция")
    if values.get("four_wheel", int(model == "four_wheel")) != int(
        model == "four_wheel"
    ):
        reasons.append(f"four_wheel не соответствует {model}")
    if values.get("source", "vesc_pwm") != "vesc_pwm" or values.get("wheels_up"):
        reasons.append("Для ездового прогона нужен vesc_pwm с колёсами на земле")
    if {"com_a", "com_b", "wheelbase_L"} <= values.keys() and not math.isclose(
        values["com_a"] + values["com_b"], values["wheelbase_L"]
    ):
        reasons.append("a+b != L")
    if not reasons:
        try:
            SimParams(**{k: values[k] for k in SIM})
            VescConfig(**{k: values[k] for k in ESC})
        except ValueError as exc:
            reasons.append(str(exc))
    return records, values, reasons


def inspect(doc: dict, key: str, model: str) -> dict:
    base = records_for(doc, key)
    sections = {
        section: {
            name: base.get(
                name, {"status": "unknown", "value": None, "unit": UNITS[name]}
            )
            for name in sorted(names)
        }
        for section, names in SECTIONS.items()
    }
    return {
        "inputs_sha256": inputs_hash(doc, key),
        "sections": sections,
        "derived": {k: v for k, v in base.items() if v["status"] == "derived"},
        "setup": doc["setups"][key],
        "unknown": sorted(UNITS.keys() - base.keys()),
        "strict": resolve(doc, key, model)[2],
        "sil": resolve(doc, key, model, True)[2],
    }


def compare(old: dict, new: dict) -> dict:
    if old["vehicle_id"] != new["vehicle_id"]:
        raise ValueError("Разные машины")
    before, after = validate(old), validate(new)
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    components = {k for k in COMPONENTS if old["components"][k] != new["components"][k]}
    stale = set()
    if components:
        stale.update(
            [
                "mass",
                "FL",
                "FR",
                "RL",
                "RR",
                "com_a",
                "com_b",
                "y_cg",
                "com_height_m",
                "Iz",
                "Ixx_s",
                "Iyy_s",
                "sag",
                "imu_offset_x_m",
                "imu_offset_y_m",
                "imu_z",
            ]
        )
    if "motor" in components or "esc" in components:
        stale.update(ESC)
        stale.update(("hw", "fw"))
        stale.add("kv")
    if components & {"motor", "pinion", "wheels"}:
        stale.update(("gear_ratio", "efficiency", "wheel_inertia_eq_kg_m2"))
    if "battery" in components:
        stale.update(
            [
                "cells",
                "battery_mass",
                "battery_x",
                "battery_y",
                "battery_z",
                "voc_v",
                "battery_ohm",
                "cut_start_v",
                "cut_end_v",
                "regen_start_v",
                "regen_end_v",
            ]
        )
    if "imu" in components:
        stale.update(
            k for k in UNITS if k.startswith(("imu_", "gyro_", "accel_", "road_"))
        )
    setups = {
        k
        for k in old["setups"].keys() | new["setups"].keys()
        if old["setups"].get(k) != new["setups"].get(k)
    }
    if setups:
        stale.update(CONTACT)
    if "wheels" in components or any(
        old["setups"][k]["tires"] != new["setups"][k]["tires"]
        for k in old["setups"].keys() & new["setups"].keys()
    ):
        stale.update(CONTACT)
        stale.update(
            ("wheel_radius_m", "wheel_inertia_kg_m2", "wheel_mass", "diameter", "width")
        )
    if components & {"motor", "pinion"}:
        stale.update(TEETH)
    if changed or components or setups or old["revision"] != new["revision"]:
        stale.update(("fits", "validation"))
    return {
        "components": sorted(components),
        "changed": sorted(changed),
        "setups": sorted(setups),
        "review": sorted(stale),
    }


def revise(doc: dict, revision: str, components: dict) -> dict:
    """Начать новую сборку. История остаётся в исходном файле и снимках."""
    labels(revision)
    if revision == doc["revision"]:
        raise ValueError("Нужна новая ревизия")
    new = copy.deepcopy(doc)
    new["revision"] = revision
    new["date"] = None
    new["components"].update(components)
    review = compare(doc, new)["review"]
    for setup in new["setups"].values():
        setup["assumptions"] = []
        setup["basis"] = None
        if "wheels" in components:
            setup["state"] = "planned"
    for obj in [new, *new["setups"].values()]:
        for group in obj["observations"]:
            for name in review:
                group["values"].pop(name, None)
        obj["observations"] = [
            g for g in obj["observations"] if g["values"] and g["status"] != "fitted"
        ]
    validate(new)
    return new
