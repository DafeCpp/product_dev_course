"""LOS-594. CLI паспортов и воспроизводимых прогонов."""

import argparse
import json
from pathlib import Path

from simlib.passport_run import build, code_hash, smoke, validate_runs
from simlib.passports import compare, digest, inspect, load, unique


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("inspect", "build", "diff", "replay", "validate"):
        p = sub.add_parser(action)
        p.add_argument("input")
        if action in ("inspect", "build"):
            p.add_argument("--setup")
            p.add_argument(
                "--model", default="bicycle", choices=["bicycle", "four_wheel"]
            )
        if action == "build":
            p.add_argument("--revision", required=True)
            p.add_argument("--allow-assumptions", action="store_true")
            p.add_argument("--out", required=True, type=Path)
        if action in ("diff", "validate"):
            p.add_argument("other")
    args = parser.parse_args()
    try:
        if args.action in ("replay", "validate"):
            envelope = json.loads(
                Path(args.input).read_text(), object_pairs_hook=unique
            )
            snap = envelope["snapshot"]
            if digest(snap) != envelope["sha256"] or snap["schema"] != "rc-run-1":
                raise ValueError("Повреждён снимок")
            if snap["code_sha256"] != code_hash():
                raise ValueError("Верните версию simlib из снимка")
            result = (
                smoke(snap)
                if args.action == "replay"
                else validate_runs(snap, args.other)
            )
        else:
            doc = load(args.input)
            if args.action == "diff":
                result = compare(doc, load(args.other))
            elif args.action == "inspect":
                result = {
                    k: inspect(doc, k, args.model)
                    for k in ([args.setup] if args.setup else doc["setups"])
                }
                result.update(
                    identity={
                        k: v
                        for k, v in doc.items()
                        if k not in ("observations", "setups")
                    }
                )
            else:
                if doc["revision"] != args.revision:
                    raise ValueError("Не та ревизия")
                key = args.setup
                if key is None and len(doc["setups"]) == 1:
                    key = next(iter(doc["setups"]))
                if key not in doc["setups"]:
                    raise ValueError("Укажите --setup из " + str(list(doc["setups"])))
                snap = build(doc, key, args.model, args.allow_assumptions)
                result = {"assumptions": snap["assumptions"], "run": smoke(snap)}
                with args.out.open("x") as f:
                    json.dump(
                        {"snapshot": snap, "sha256": digest(snap)},
                        f,
                        ensure_ascii=False,
                        sort_keys=True,
                        indent=2,
                        allow_nan=False,
                    )
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
