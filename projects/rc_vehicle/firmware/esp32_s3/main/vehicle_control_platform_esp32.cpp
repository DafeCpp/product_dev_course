#include "vehicle_control_platform_esp32.hpp"

#include <cstdio>
#include <cstring>
#include <firmware_common/esp32/ws_telem_channel.hpp>

#include "config.hpp"
#include "control_components.hpp"  // rc_vehicle::TelemetrySnapshot, BuildTelemJson
#include "crash_logger.hpp"
#include "diagnostics_reporter.hpp"  // rc_vehicle::DiagnosticsSnapshot, EmitDiagnostics
#include "drive_speed_profile.hpp"
#include "esp_log.h"
#include "esp_task_wdt.h"
#include "esp_timer.h"
#include "failsafe.hpp"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "imu.hpp"
#include "imu_calibration_nvs.hpp"
#include "mag.hpp"
#include "mag_calibration_nvs.hpp"
#include "motor_config_nvs.hpp"
#include "nvs.h"
#include "pwm_control.hpp"
#include "rc_input.hpp"
#include "rc_link_monitor.hpp"  // rc_vehicle::RcLinkEvent, FormatRcLinkEvent
#include "rc_vehicle_common.hpp"
#include "stabilization_config_nvs.hpp"
#include "vesc_uart.hpp"

namespace rc_vehicle {

static const char* TAG = "platform_esp32";

// Константы для задачи control loop
static constexpr uint32_t CONTROL_TASK_STACK = 12288;
static constexpr UBaseType_t CONTROL_TASK_PRIORITY = configMAX_PRIORITIES - 1;

// Канал WS-телеметрии: единственный экземпляр на прошивку (один control
// loop — один продьюсер).
static firmware_common::esp32::WsTelemChannel<TelemetrySnapshot> g_ws_telem;

esp_err_t RcWsTelemStart() { return g_ws_telem.Start(&BuildTelemJson); }

/**
 * LOS-252: очередь длины 1 (xQueueOverwrite) + низкоприоритетная задача,
 * форматирующая и печатающая диагностику (DIAG/IMU/EKF-строки, LogCoreLoad())
 * из POD-снимка — тот же паттерн, что WsTelemChannel для телеметрии (FW-RF8),
 * но без шаблона: единственный потребитель (DiagnosticsSnapshot), не общая
 * ESP32-инфраструктура — не тянем rc_vehicle-типы в firmware_common/esp32/.
 *
 * В отличие от WS-телеметрии не требует готовности httpd/WS (Log()/
 * LogCoreLoad() работают с самого старта) — запускается прямо в конструкторе
 * VehicleControlPlatformEsp32, без отдельного Start()-вызова из main.cpp.
 *
 * LOS-216: та же задача печатает события RC-связи (RcLinkEvent). Это не
 * «последний снимок», а события — для них отдельная очередь с xQueueSend без
 * ожидания (переполнение = событие теряется, control loop не блокируется).
 * Задача ждёт диагностику не дольше kRcPollTicks, чтобы события RC попадали
 * в serial без задержки до следующего DIAG-интервала.
 */
class DiagLogTask {
 public:
  // LOS-252: core_id по умолчанию 0 — см. аналогичный комментарий у
  // WsTelemChannel::Start(); не даём низкоприоритетным таскам конкурировать
  // за core1 с control loop'ом (закреплён за core1 в CreateTask).
  esp_err_t Start(VehicleControlPlatform& platform,
                  const char* task_name = "diag_log", UBaseType_t prio = 3,
                  uint32_t stack = 8192, BaseType_t core_id = 0) {
    if (queue_ != nullptr) {
      return ESP_OK;
    }
    platform_ = &platform;
    queue_ = xQueueCreate(1, sizeof(DiagnosticsSnapshot));
    if (queue_ == nullptr) {
      return ESP_ERR_NO_MEM;
    }
    rc_queue_ = xQueueCreate(kRcQueueLen, sizeof(RcLinkEvent));
    if (rc_queue_ == nullptr) {
      vQueueDelete(queue_);
      queue_ = nullptr;
      return ESP_ERR_NO_MEM;
    }
    if (xTaskCreatePinnedToCore(&DiagLogTask::TaskEntry, task_name, stack, this,
                                prio, nullptr, core_id) != pdPASS) {
      vQueueDelete(queue_);
      vQueueDelete(rc_queue_);
      queue_ = nullptr;
      rc_queue_ = nullptr;
      return ESP_ERR_NO_MEM;
    }
    return ESP_OK;
  }

  /** Не блокирует вызывающий поток; безопасно вызывать из control loop. */
  void Enqueue(const DiagnosticsSnapshot& snap) {
    if (queue_ == nullptr) {
      return;
    }
    xQueueOverwrite(queue_, &snap);
  }

  /** Не блокирует: при полной очереди событие отбрасывается. */
  void EnqueueRcLink(const RcLinkEvent& evt) {
    if (rc_queue_ == nullptr) {
      return;
    }
    xQueueSend(rc_queue_, &evt, 0);
  }

 private:
  static void TaskEntry(void* arg) { static_cast<DiagLogTask*>(arg)->Run(); }

  void Run() {
    DiagnosticsSnapshot snap{};
    RcLinkEvent evt{};
    for (;;) {
      if (xQueueReceive(queue_, &snap, kRcPollTicks) == pdTRUE) {
        EmitDiagnostics(*platform_, snap);
      }
      while (xQueueReceive(rc_queue_, &evt, 0) == pdTRUE) {
        platform_->Log(evt.kind == RcLinkEvent::Kind::Lost ? LogLevel::Warning
                                                           : LogLevel::Info,
                       FormatRcLinkEvent(evt));
      }
    }
  }

  static constexpr UBaseType_t kRcQueueLen = 8;
  static constexpr TickType_t kRcPollTicks = pdMS_TO_TICKS(100);

  QueueHandle_t queue_ = nullptr;
  QueueHandle_t rc_queue_ = nullptr;
  VehicleControlPlatform* platform_ = nullptr;
};

static DiagLogTask g_diag_log_task;

// ─────────────────────────────────────────────────────────────────────────
// Конструктор / Деструктор
// ─────────────────────────────────────────────────────────────────────────

VehicleControlPlatformEsp32::VehicleControlPlatformEsp32()
    : failsafe_(FAILSAFE_TIMEOUT_MS) {
  cmd_queue_ = xQueueCreate(1, sizeof(WifiCmd));
  // LOS-252: диагностика не зависит от httpd/WS (в отличие от g_ws_telem,
  // запускаемого явно из main.cpp после WebSocketRegisterUri()) — можно
  // стартовать сразу здесь.
  if (g_diag_log_task.Start(*this) != ESP_OK) {
    ESP_LOGE(TAG, "Failed to start diagnostics log task");
  }
}

VehicleControlPlatformEsp32::~VehicleControlPlatformEsp32() {
  if (cmd_queue_) {
    vQueueDelete(cmd_queue_);
  }
}

// ─────────────────────────────────────────────────────────────────────────
// Инициализация
// ─────────────────────────────────────────────────────────────────────────

namespace {
// Reserve the entire active session BEFORE arming. A power cut even one
// instruction after a trip must not depend on a deferred flash write.
// An unprovisioned, corrupt or dirty record cannot authorize a clean start.
void SealProtectionSession(protection::Profile& policy) {
  policy.journal_ready = false;
  policy.restore_latch = true;
  nvs_handle_t handle;
  if (nvs_open("rc_guard", NVS_READWRITE, &handle) != ESP_OK) return;
  uint32_t clean = 0;
  bool provisioned = nvs_get_u32(handle, "clean_rev", &clean) == ESP_OK &&
                     clean == policy.revision;
  if (nvs_set_u32(handle, "clean_rev", 0) == ESP_OK &&
      nvs_commit(handle) == ESP_OK) {
    policy.journal_ready = true;
    policy.restore_latch = !provisioned;
  }
  nvs_close(handle);
}
}  // namespace

std::expected<void, PlatformError> VehicleControlPlatformEsp32::InitPwm() {
  // LOS-19: профиль мотора читается один раз при загрузке; нет записи —
  // штатный brushed ESC, как до появления профилей.
  MotorConfig motor = MotorConfig::Defaults(MotorProfile::BrushedPwm);
  (void)motor_config_nvs::Load(motor);
  // No road-approved battery / PPM combination is available. Synthetic
  // monitoring is immutable until reboot. Never downgrade active on UART loss.
  if (motor.profile == MotorProfile::VescPwm) {
    protection_profile_ = protection::Bench(motor);
    if (protection_profile_.mode == protection::Mode::Active)
      SealProtectionSession(protection_profile_);
  }
  if (motor.profile == MotorProfile::VescPwm && VescUartInit() != 0) {
    // Не фатально: газ идёт по PWM, без UART пропадает только телеметрия.
    Log(LogLevel::Warning, "VESC UART telemetry init failed");
  }
  return (PwmControlInit(motor) == 0)
             ? std::expected<void, PlatformError>{}
             : std::unexpected(PlatformError::PwmInitFailed);
}

std::expected<void, PlatformError> VehicleControlPlatformEsp32::InitRc() {
  return (RcInputInit() == 0) ? std::expected<void, PlatformError>{}
                              : std::unexpected(PlatformError::RcInitFailed);
}

std::expected<void, PlatformError> VehicleControlPlatformEsp32::InitImu() {
  return (ImuInit() == 0) ? std::expected<void, PlatformError>{}
                          : std::unexpected(PlatformError::ImuInitFailed);
}

std::expected<void, PlatformError> VehicleControlPlatformEsp32::InitFailsafe() {
  // Failsafe инициализируется в конструкторе
  return std::expected<void, PlatformError>{};
}

// ─────────────────────────────────────────────────────────────────────────
// Время
// ─────────────────────────────────────────────────────────────────────────

uint32_t VehicleControlPlatformEsp32::GetTimeMs() const noexcept {
  return static_cast<uint32_t>(esp_timer_get_time() / 1000);
}

uint64_t VehicleControlPlatformEsp32::GetTimeUs() const noexcept {
  return esp_timer_get_time();
}

// ─────────────────────────────────────────────────────────────────────────
// Логирование
// ─────────────────────────────────────────────────────────────────────────

void VehicleControlPlatformEsp32::Log(LogLevel level,
                                      std::string_view msg) const {
  // Создаём null-terminated строку для ESP_LOG*
  char buffer[256];
  size_t len = std::min(msg.size(), sizeof(buffer) - 1);
  std::memcpy(buffer, msg.data(), len);
  buffer[len] = '\0';

  switch (level) {
    case LogLevel::Info:
      ESP_LOGI(TAG, "%s", buffer);
      break;
    case LogLevel::Warning:
      ESP_LOGW(TAG, "%s", buffer);
      break;
    case LogLevel::Error:
      ESP_LOGE(TAG, "%s", buffer);
      break;
  }
}

void VehicleControlPlatformEsp32::LogCoreLoad() const {
  // LOS-219/250: узнать, простаивает ли ядро с веб-стеком (httpd/WS без
  // core-affinity, WiFi driver task пиннен на core 0), пока control-таск
  // (core 1, макс. приоритет) перегружен. Нужны CONFIG_FREERTOS_USE_
  // TRACE_FACILITY и CONFIG_FREERTOS_GENERATE_RUN_TIME_STATS (sdkconfig.
  // defaults). ulRunTimeCounter кумулятивен с загрузки, не скользящее окно —
  // достаточно для диагностической сессии в несколько минут.
  //
  // Не используем TaskStatus_t::xCoreID — его наличие в структуре зависит
  // от configTASKLIST_INCLUDE_COREID / CONFIG_FREERTOS_VTASKLIST_INCLUDE_
  // COREID, а на некоторых версиях/конфигурациях ESP-IDF (SMP-ядро) это
  // поле в структуре отсутствует вовсе — компиляция падает. Вместо этого
  // ищем задачи с именами "IDLE0"/"IDLE1": эта нумерация — часть самого
  // FreeRTOS-Kernel (tasks.c, prvCreateIdleTasks(), не Kconfig-опция) и
  // одинакова на всех версиях с configNUMBER_OF_CORES > 1.
  // Код-ревью PR #297: uxTaskGetSystemState() не отдаёт частичный результат
  // и total_run_time при массиве меньше текущего числа задач (вернёт 0
  // задач) — молча теряем диагностику именно на полностью загруженной
  // системе (WiFi+HTTP+DNS+WS+UDP+control+...), ради которой она и нужна.
  // Проверяем живое число задач и явно предупреждаем, если не влезаем,
  // вместо тихого no-op.
  constexpr UBaseType_t kMaxTasks = 32;
  static TaskStatus_t
      task_status[kMaxTasks];  // static — не в стеке control-таска
  const UBaseType_t live_task_count = uxTaskGetNumberOfTasks();
  if (live_task_count > kMaxTasks) {
    ESP_LOGW(TAG, "LogCoreLoad: %u tasks > kMaxTasks=%u, пропущено",
             static_cast<unsigned>(live_task_count),
             static_cast<unsigned>(kMaxTasks));
    return;
  }

  configRUN_TIME_COUNTER_TYPE total_run_time = 0;
  const UBaseType_t num_tasks =
      uxTaskGetSystemState(task_status, kMaxTasks, &total_run_time);
  if (total_run_time == 0) return;

  // Код-ревью PR #297: pulTotalRunTime у uxTaskGetSystemState() —
  // ЕДИНЫЙ общий счётчик (*pulTotalRunTime = portGET_RUN_TIME_COUNTER_
  // VALUE(); см. FreeRTOS-Kernel/tasks.c), а НЕ сумма per-task счётчиков
  // по обоим ядрам. Задача исполняется только на ОДНОМ ядре одновременно,
  // поэтому её доля от total_run_time — это уже её доля от общего
  // таймлайна; деление на configNUMBER_OF_CORES было ошибкой и удваивало
  // все проценты (IDLE, занимающий 100% своего ядра, показывал бы 200%,
  // busy% уходил в -100%).
  float idle_pct[2] = {-1.f, -1.f};  // -1 = не найдено (< 2 ядер/имя другое)

  // Код-ревью PR #297: сканируем ВСЕ num_tasks на IDLE0/IDLE1 независимо
  // от заполненности текстового буфера — иначе на системе с большим
  // числом задач переполнение buffer[] могло прервать цикл ДО того, как
  // встретится IDLE-задача, и её % терялся бы молча (не просто не попадал
  // бы в текстовую строку). Буфер ограничивает только вывод текста.
  char buffer[400];
  int off = snprintf(buffer, sizeof(buffer), "CORE TASKS:");
  for (UBaseType_t i = 0; i < num_tasks; ++i) {
    const auto& t = task_status[i];
    const float pct = 100.f * static_cast<float>(t.ulRunTimeCounter) /
                      static_cast<float>(total_run_time);
    if (strcmp(t.pcTaskName, "IDLE0") == 0) {
      idle_pct[0] = pct;
    } else if (strcmp(t.pcTaskName, "IDLE1") == 0) {
      idle_pct[1] = pct;
    }
    if (off > 0 && off < static_cast<int>(sizeof(buffer)) - 32) {
      off += snprintf(buffer + off, sizeof(buffer) - off, " %s=%.1f%%",
                      t.pcTaskName, pct);
    }
  }
  ESP_LOGI(TAG, "%s", buffer);

  char summary[96];
  int soff = 0;
  for (int c = 0; c < 2; ++c) {
    if (idle_pct[c] < 0.f) continue;  // "IDLEc" не найден — не печатаем
    soff += snprintf(summary + soff, sizeof(summary) - soff,
                     "core%d_busy=%.1f%% ", c, 100.f - idle_pct[c]);
  }
  ESP_LOGI(TAG, "CORE LOAD: %s", summary);
}

// ─────────────────────────────────────────────────────────────────────────
// IMU
// ─────────────────────────────────────────────────────────────────────────

std::optional<ImuData> VehicleControlPlatformEsp32::ReadImu() {
  ImuData data{};
  if (ImuRead(data) == 0) {
    NormalizeMountedImuToVehicleFrame(data);
    return data;
  }
  return std::nullopt;
}

int VehicleControlPlatformEsp32::GetImuLastWhoAmI() const noexcept {
  return ImuGetLastWhoAmI();
}

std::optional<bool> VehicleControlPlatformEsp32::CheckImuWhoAmI() {
  const int rc = ImuCheckWhoAmI();
  if (rc == -2) return std::nullopt;
  return rc == 0;
}

// ─────────────────────────────────────────────────────────────────────────
// Магнитометр
// ─────────────────────────────────────────────────────────────────────────

bool VehicleControlPlatformEsp32::InitMag() { return MagInit() == 0; }

std::optional<MagData> VehicleControlPlatformEsp32::ReadMag() {
  MagData data{};
  if (MagRead(data) == 0) {
    return data;
  }
  return std::nullopt;
}

const char* VehicleControlPlatformEsp32::GetMagSensorName() const noexcept {
  return MagGetSensorName();
}

bool VehicleControlPlatformEsp32::SaveMagCalib(const MagCalibData& data) {
  return mag_nvs::Save(data) == ESP_OK;
}

bool VehicleControlPlatformEsp32::LoadMagCalib(MagCalibData& data) {
  return mag_nvs::Load(data) == ESP_OK;
}

bool VehicleControlPlatformEsp32::EraseMagCalib() {
  return mag_nvs::Erase() == ESP_OK;
}

// ─────────────────────────────────────────────────────────────────────────
// Калибровка IMU
// ─────────────────────────────────────────────────────────────────────────

std::optional<ImuCalibData> VehicleControlPlatformEsp32::LoadCalib() {
  ImuCalibData data{};
  if (imu_nvs::Load(data) == ESP_OK && data.valid) {
    return data;
  }
  return std::nullopt;
}

std::expected<void, PlatformError> VehicleControlPlatformEsp32::SaveCalib(
    const ImuCalibData& data) {
  return (imu_nvs::Save(data) == ESP_OK)
             ? std::expected<void, PlatformError>{}
             : std::unexpected(PlatformError::CalibSaveFailed);
}

std::expected<void, PlatformError> VehicleControlPlatformEsp32::SaveComOffset(
    const float offset[2]) {
  return (imu_nvs::SaveComOffset(offset) == ESP_OK)
             ? std::expected<void, PlatformError>{}
             : std::unexpected(PlatformError::CalibSaveFailed);
}

bool VehicleControlPlatformEsp32::LoadComOffset(float offset[2]) {
  return imu_nvs::LoadComOffset(offset) == ESP_OK;
}

// ─────────────────────────────────────────────────────────────────────────
// Stabilization Config
// ─────────────────────────────────────────────────────────────────────────

std::optional<StabilizationConfig>
VehicleControlPlatformEsp32::LoadStabilizationConfig() {
  StabilizationConfig config{};
  if (stab_config_nvs::Load(config) == ESP_OK && config.IsValid()) {
    return config;
  }
  return std::nullopt;
}

std::optional<StabilizationConfig>
VehicleControlPlatformEsp32::LoadStabilizationConfig(DriveMode mode) {
  StabilizationConfig config{};
  if (stab_config_nvs::Load(mode, config) == ESP_OK && config.IsValid()) {
    return config;
  }
  return std::nullopt;
}

std::expected<void, PlatformError>
VehicleControlPlatformEsp32::SaveStabilizationConfig(
    const StabilizationConfig& config) {
  return (stab_config_nvs::Save(config) == ESP_OK)
             ? std::expected<void, PlatformError>{}
             : std::unexpected(PlatformError::CalibSaveFailed);
}

// ─────────────────────────────────────────────────────────────────────────
// RC Input
// ─────────────────────────────────────────────────────────────────────────

std::optional<RcCommand> VehicleControlPlatformEsp32::GetRc() {
  auto throttle = RcInputReadThrottle();
  auto steering = RcInputReadSteering();

  if (throttle.has_value() && steering.has_value()) {
    return RcCommand{.throttle = *throttle, .steering = *steering};
  }
  return std::nullopt;
}

std::optional<RcInputStats> VehicleControlPlatformEsp32::GetRcStats() {
  return RcInputGetStats();
}

protection::Profile VehicleControlPlatformEsp32::ProtectionProfile()
    const noexcept {
  return protection_profile_;
}

DriveSpeedProfile VehicleControlPlatformEsp32::GetDriveSpeedProfile()
    const noexcept {
  return PwmControlGetMotorConfig().profile == MotorProfile::VescPwm
             ? kDriveSpeedProfile
             : DriveSpeedProfile{};
}

std::optional<EscTelemetry> VehicleControlPlatformEsp32::GetEscTelemetry(
    EnergySnapshot& energy) {
  return VescUartGetTelemetry(energy);
}

void VehicleControlPlatformEsp32::PublishRcLinkEvent(const RcLinkEvent& evt) {
  // LOS-216: как PublishDiagnostics — из control loop только очередь.
  g_diag_log_task.EnqueueRcLink(evt);
}

// ─────────────────────────────────────────────────────────────────────────
// PWM Output
// ─────────────────────────────────────────────────────────────────────────

void VehicleControlPlatformEsp32::SetPwm(float throttle,
                                         float steering) noexcept {
  PwmControlSetThrottle(throttle);
  PwmControlSetSteering(steering);
}

void VehicleControlPlatformEsp32::SetPwmNeutral() noexcept {
  PwmControlSetNeutral();
}

// ─────────────────────────────────────────────────────────────────────────
// Failsafe
// ─────────────────────────────────────────────────────────────────────────

bool VehicleControlPlatformEsp32::FailsafeUpdate(bool rc_active,
                                                 bool wifi_active) {
  uint32_t now_ms = GetTimeMs();
  auto state = failsafe_.Update(now_ms, rc_active, wifi_active);
  return state == FailsafeState::Active;
}

bool VehicleControlPlatformEsp32::FailsafeIsActive() const noexcept {
  return failsafe_.IsActive();
}

// ─────────────────────────────────────────────────────────────────────────
// WebSocket
// ─────────────────────────────────────────────────────────────────────────

unsigned VehicleControlPlatformEsp32::GetWebSocketClientCount() const noexcept {
  return firmware_common::esp32::WebSocketGetClientCount();
}

void VehicleControlPlatformEsp32::PublishTelem(const TelemetrySnapshot& snap) {
  // FW-RF8: из control loop — только публикация POD-снимка в очередь (memcpy,
  // без аллокаций). Построение JSON и отправку по WS делает telem-задача.
  g_ws_telem.Enqueue(snap);
}

// ─────────────────────────────────────────────────────────────────────────
// Диагностика
// ─────────────────────────────────────────────────────────────────────────

void VehicleControlPlatformEsp32::PublishDiagnostics(
    const DiagnosticsSnapshot& snap) {
  // LOS-252: как PublishTelem — из control loop только публикация снимка.
  // Форматирование (LogFormat/iostream) и LogCoreLoad() делает diag-задача.
  g_diag_log_task.Enqueue(snap);
}

// ─────────────────────────────────────────────────────────────────────────
// Wi-Fi команды
// ─────────────────────────────────────────────────────────────────────────

std::optional<RcCommand> VehicleControlPlatformEsp32::TryReceiveWifiCommand() {
  if (!cmd_queue_) return std::nullopt;

  WifiCmd cmd;
  if (xQueueReceive(cmd_queue_, &cmd, 0) == pdTRUE) {
    return RcCommand{.throttle = cmd.throttle, .steering = cmd.steering};
  }
  return std::nullopt;
}

void VehicleControlPlatformEsp32::SendWifiCommand(float throttle,
                                                  float steering) {
  if (!cmd_queue_) return;

  WifiCmd cmd = {
      .throttle = ClampNormalized(throttle),
      .steering = ClampNormalized(steering),
  };
  xQueueOverwrite(cmd_queue_, &cmd);
}

// ─────────────────────────────────────────────────────────────────────────
// Задачи и синхронизация
// ─────────────────────────────────────────────────────────────────────────

std::expected<void, PlatformError> VehicleControlPlatformEsp32::CreateTask(
    void (*entry)(void*), void* arg) {
  BaseType_t result =
      xTaskCreatePinnedToCore(entry, "vehicle_ctrl", CONTROL_TASK_STACK, arg,
                              CONTROL_TASK_PRIORITY, nullptr, 1);
  return (result == pdPASS) ? std::expected<void, PlatformError>{}
                            : std::unexpected(PlatformError::TaskCreateFailed);
}

void VehicleControlPlatformEsp32::DelayUntilNextTick(uint32_t period_ms) {
  if (!wake_time_initialized_) {
    last_wake_time_ = xTaskGetTickCount();
    wake_time_initialized_ = true;
  }
  const TickType_t period_ticks = pdMS_TO_TICKS(period_ms);
  vTaskDelayUntil(&last_wake_time_, period_ticks ? period_ticks : 1);
}

// ─────────────────────────────────────────────────────────────────────────
// Watchdog
// ─────────────────────────────────────────────────────────────────────────

void VehicleControlPlatformEsp32::RegisterTaskWdt() {
  esp_err_t err = esp_task_wdt_add(nullptr);  // nullptr = текущая задача
  if (err != ESP_OK) {
    ESP_LOGW(TAG, "Failed to register control task in WDT: %s",
             esp_err_to_name(err));
  } else {
    ESP_LOGI(TAG, "Control task registered in Task WDT");
  }
}

void VehicleControlPlatformEsp32::FeedTaskWdt() noexcept {
  esp_task_wdt_reset();
  CrashLoggerTick(static_cast<uint32_t>(esp_timer_get_time() / 1000));
}

}  // namespace rc_vehicle
