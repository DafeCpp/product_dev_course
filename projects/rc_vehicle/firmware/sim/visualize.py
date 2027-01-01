"""Generate the RC demo replay from the repository root."""

import os
from pathlib import Path
import tempfile
import webbrowser

import pytest

SCENARIOS = (
    "reports/force_trail_demo.py",
    "tests/test_four_wheel.py::test_mirror_and_balance",
    "tests/test_four_wheel.py::test_local_ice_and_restored_grip",
    "tests/test_four_wheel.py::test_reverse_and_step_convergence",
)


def main() -> int:
    report = Path("build/rc-sim/replay.html").resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    os.chdir(Path(__file__).resolve().parent)
    # Avoid opening an old report if pytest fails or produces no HTML.
    with tempfile.TemporaryDirectory(dir=report.parent) as tmp:
        output = Path(tmp) / report.name
        status = pytest.main([
            "-q", "-p", "simlib.pytest_replay", f"--force-replay={output}", *SCENARIOS,
        ])
        if status:
            return int(status)
        if not output.is_file() or not output.stat().st_size:
            raise SystemExit("pytest не создал отчёт RC-симулятора")
        output.replace(report)

    print(f"Отчёт RC-симулятора: {report}", flush=True)
    if os.environ.get("RC_SIM_OPEN", "1") != "0":
        try:
            if webbrowser.open_new_tab(report.as_uri()):
                return 0
        except (webbrowser.Error, OSError) as exc:
            print(exc)
        print("Не удалось запустить браузер. Откройте отчёт по пути выше.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
