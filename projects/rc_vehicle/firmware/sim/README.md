# rc-sim — физ-модель машинки для SIL-симуляции (FW-S2.4)

Часть эпика [FW-S2](../tasks/FW-S2-sil-physics-model-epic.md). Чистый Python
(numpy): модель динамики RC-машины + синтез **сырых** сенсоров в единицах
прошивки (accel g, gyro dps, mag мГс).

## Состав

- `simlib/sim_params.py` — `SimParams`: масса, база, ЦМ, жёсткость увода, мотор
  (τ, breakaway), серво (лимит, slew), ориентация IMU. Подгонка под реальные
  логи — FW-S2.6, готовые наборы параметров — FW-S2.9 (профили).
- `simlib/profiles.py` + `simlib/data/profiles/*.json` — именованные профили
  параметров (FW-S2.9).
- `simlib/vehicle_model.py` — `VehicleModel`: кинематический велосипед
  (`ψ̇ = v·tan(δ)/L`) + опциональный динамический (боковой увод Caf/Car; оси
  связаны, как у твёрдого тела: `v̇x = Fx/m + r·vy`, `v̇y = Fy/m − r·vx`,
  поэтому занос тратит скорость, LOS-380); мотор первого порядка, серво со slew. `SimParams.tire_mu > 0` включает предел
  сцепления (LOS-370): пробуксовку колёс сверх μ·N (`StepOutput.wheel_speed`,
  `slip_ratio`) и насыщение боковой силы осей по эллипсу трения; доля тяги на
  переднюю ось — `drive_front_share`. По умолчанию `tire_mu = 0`: шины
  линейные, как раньше.
- `simlib/sensors.py` — синтез accel/gyro/mag и детерминированная модель
  дорожного возбуждения IMU (LOS-287).
- `simlib/frame.py` — `SensorFrame.to_csv()`: формат кадра **совпадает** с
  протоколом `sim_host` (FW-S2.1, `ParseInputLine`). Бинд к exe — в FW-S2.5.

## Координаты и боковое скольжение

В системе кузова ось +x направлена вперёд, +y — влево.
В неподвижной системе мира +X и +Y совпадают с этими направлениями
при курсе `ψ = 0`. Положительный курс отсчитывается от +X к +Y
против часовой стрелки при взгляде сверху. Координаты `state.x` и
`state.y` заданы в метрах в системе мира.

На каждом шаге `VehicleModel.step()` сначала обновляет скорости
`vx = state.v`, `vy = state.vy` (м/с) и угловую скорость `r` (рад/с),
затем курс `ψ ← ψ + r·dt`. Матрица поворота на обновлённый курс
переводит обе компоненты скорости в мировые оси без изменения модуля.

```text
[ ΔX ]        [ cos ψ  −sin ψ ] [ vx ]
[ ΔY ] = dt · [ sin ψ   cos ψ ] [ vy ]
```

Курс задаёт направление носа машины. При ненулевой скорости направление
движения равно `ψ + atan2(vy, vx)` по модулю 2π. Например, при `ψ = 0`
и `vy < 0` машина смещается к −Y даже без изменения курса. Так боковое
скольжение в повороте или на поперечном уклоне меняет траекторию.
Кинематическая ветка задаёт `vy = 0`, поэтому машина перемещается вдоль
продольной оси, при заднем ходе — в сторону, противоположную носу.

## Replay записанной телеметрии (FW-S2.2)

- `simlib/replay.py` — `load_telemetry_csv()` (формат прошивки → кадры) +
  `find_invariant_violations()` (нет NaN, throttle/steering ∈ [-1,1], EKF не
  расходится). Необязательные колонки `rc_present`/`wifi_present` позволяют
  воспроизводить потерю источника управления без изменения сенсорных данных.
- `simlib/sim_host_runner.py` — `find_sim_host()` + `run_batch()`: прогон через
  `sim_host` (FW-S2.1) в batch-режиме, фиделити «со средней точки»
  (`--identity-calib`); реальные LOS-31 вырезки используют калибровку
  перевёрнутого монтажа (`--inverted-z-calib`, gravity=(0,0,-1),
  forward=(1,0,0)) и при необходимости saved hard-iron/PCA mag calibration
  (`--mag-calib`). Для сценариев также можно восстановить drive mode,
  стабилизацию и записанные пороги oversteer.
- `tests/fixtures/rides/` — golden-фикстуры, provenance и воспроизводимая
  нарезка реальных эпизодов.
- `tests/test_scenario_replay.py` — LOS-31: наклон, failsafe, oversteer,
  прямая и задний ход с допусками вместо точного сравнения float.
  Телеметрийные срезы ≈100 Гц линейно интерполируются на тики
  2 мс, чтобы `HostStep()` шёл с производственной частотой 500 Гц;
  сценарные ассерты выбирают выходы, ближайшие к исходным строкам.

Для replay-теста нужен собранный `sim_host`:
```bash
cd projects/rc_vehicle/firmware/tests && cmake -B build && cmake --build build
# путь можно переопределить: export SIM_HOST_BIN=/path/to/sim_host
```
Если бинарь не найден — replay-тест помечается skip (загрузчик/инварианты тестируются всё равно).

## Сырые RC-импульсы (LOS-216)

`SensorFrame.rc_pulse_us=(thr_us, str_us)` добавляет к кадру поля 18-19:
прошивка получает RC через настоящий `RcPulseDecoder` (как ISR на ESP32), а
не готовую команду; 0 — канал молчит. `run_batch(..., log_lines=[])`
запускает `sim_host --log` и собирает serial-лог прошивки (сообщения
`RC LOST`/`RC restored`). Сценарии — `tests/test_rc_link.py`: ручка у упора в
Kids Mode, пропадание приёмника, импульсы вне окна, приёмник не подключён.

## Closed-loop SIL (FW-S2.5)

`simlib/closed_loop.py` — `ClosedLoopSim`: замыкает Python-модель ↔ `sim_host`
(interactive). На тик: сценарий задаёт RC-команду → прошивка считает applied PWM
→ модель интегрирует шаг → синтезирует сырые сенсоры → обратно. Дорожный шум
включён по умолчанию и детерминирован (`noise_seed=0`); для идеализированного
сигнала используется `sensor_noise=False`. Полный тракт прошивки остаётся в
контуре.

```python
from simlib import ClosedLoopSim, find_sim_host
with ClosedLoopSim(find_sim_host()) as sim:
    rows = sim.run(600, rc_throttle=0.4, rc_steering=0.5)  # step-руль
    print(sim.model.state.psi)  # машина повернула
```

По умолчанию модель делает один шаг за тик прошивки. Для фиксированного
шага физики задайте `ClosedLoopSim(find_sim_host(), physics_dt_us=500)`.
Тогда `sim.step(dt_ms=2)` выполнит 4 подшага по 0,5 мс, а
`sim.step(dt_ms=10)` — 20. На каждом тике прошивка вызывается один раз.
На всех подшагах действуют одни и те же выходы прошивки. Следующий кадр
датчиков формируется по результату последнего подшага.

Шаг физики задаётся положительным целым числом микросекунд. Период
управления в целых миллисекундах должен быть положительным и делиться
на шаг физики без остатка после перевода в микросекунды. Иначе
`step` выдаёт `ValueError` до отправки кадра в прошивку.

Сценарии в `tests/test_closed_loop.py`: рамп газа, step-руль (симметрия),
failsafe, **регресс FW-R17** (нет фантомного руля с буста), задний ход (FW-R22),
детерминизм, финитность/диапазон.

## Валидация модели на реальных логах (FW-S2.6)

`simlib/validation.py` — прогон модели записанными командами лога и сравнение с
записанными сенсорами (yaw rate, скорость, продольное ускорение): метрики
RMSE/корреляция на канал + подгонка `SimParams` (scipy, Nelder-Mead). Прошивка
не участвует — чистая модель против записи.

```bash
python validate_logs.py path/to/telemetry_log.csv            # подгонка + метрики
python validate_logs.py path/to/telemetry_log.csv --plot out.png --dynamic
python validate_logs.py --fit-road-noise --road-logs log1.csv log2.csv \
  --profile fitted_2026_07_18 --save-profile road.json
```
Тесты (`tests/test_validation.py`) — round-trip: «запись» из модели с известными
параметрами → подгонка восстанавливает их (детерминированно, без реальных логов).
Реальный лог можно прогнать через `SIM_VALIDATION_LOG=path pytest -k real_log`.

## Профили параметров (FW-S2.9)

`simlib/profiles.py` — именованные наборы `SimParams`. Источник истины — JSON в
`simlib/data/profiles/`; у каждого профиля есть категория происхождения
(`measured` / `baseline` / `synthetic`), см. `data/profiles/PROVENANCE.md`.

```bash
python validate_logs.py --list-profiles
python validate_logs.py log.csv --profile heavy --no-fit    # оценить профиль как есть
python validate_logs.py log.csv --profile drift             # фит со старта профиля
python validate_logs.py log.csv --save-profile my.json      # подогнать под своё шасси
```
```python
from simlib import ClosedLoopSim, find_sim_host, get_profile
with ClosedLoopSim(find_sim_host(), params=get_profile("heavy")) as sim:
    sim.run(600, rc_throttle=0.4)
```
`--profile` принимает имя встроенного профиля **или** путь к JSON; при коллизии
имён выигрывает встроенный. Загрузка допускает частичный `params`: обычные поля
берутся из дефолтов, а отсутствующие `road_*` остаются нулевыми для совместимости
со старыми clean-signal профилями. `save_profile` всегда пишет полный дамп.

`fitted_2026_07_18` содержит измеренную динамику с чистыми историческими
сенсорами; `fitted_2026_08_02` добавляет измеренную дорожную модель LOS-287.
`fitted_dynamic_2026_07_18` добавляет измеренные `Caf`/`Car`/`Iz` LOS-223 и
рекомендует `dynamic=True`; параметры и сравнение с кинематикой приведены в
`reports/validation-2026-07-18.md`.
`light`/`heavy`/`drift` — расчётные из старого профиля, ни одно шасси не
взвешивалось. `light` — **не** «детский режим»: лёгкая
машина с тем же мотором разгоняется резче; лимиты для детей живут в прошивке
(`KidsMode`). `drift` требует `dynamic=True` (иначе `Caf`/`Car` не участвуют) и
осмысленен ниже критической скорости 6.0 м/с — выше линейная модель шин расходится.

`SimParams()` и `VehicleModel()` без явных `params` остаются generic RC-car
baseline: это удобно для unit-тестов формул и синтетических экспериментов.
`ClosedLoopSim()` без явных `params` моделирует реальную машинку на последнем
полностью измеренном профиле `fitted_2026_08_02` (динамика LOS-32 + дорожный шум
LOS-287). Чтобы получить старый baseline, передайте `params=SimParams()` явно.

Golden replay-фикстура генерируется на clean-signal профиле
`fitted_2026_07_18`: динамика откалибрована, но `road_*` равны нулю. Чистые
`synth_*`/`make_frame` также не добавляют шум без явного `RoadNoiseModel`.

`simulate()` также возвращает расчётный `slip_deg`; он не входит в default
`CHANNELS`, чтобы не подмешивать невалидный slip старых LOS-213 логов в fit.
Для вторичной проверки передавайте `SLIP_CHANNELS` в `channel_metrics` явно.

## Запуск тестов

```bash
cd projects/rc_vehicle/firmware/sim
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```

## Контракт кадра (17 полей CSV)

```
dt_ms, ax,ay,az, gx,gy,gz, mag_present,mx,my,mz,
rc_present,rc_thr,rc_str, wifi_present,wifi_thr,wifi_str
```
Единицы: accel g, gyro dps, mag мГс — как `ImuData`/`MagData` в прошивке.
