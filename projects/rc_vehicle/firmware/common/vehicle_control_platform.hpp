#pragma once
#include <cstdint>
#include <expected>
#include <optional>
#include <string_view>

#include "drive_protection.hpp"
#include "drive_speed.hpp"
#include "energy_meter.hpp"
#include "esc_telemetry.hpp"
#include "imu_calibration.hpp"
#include "mag_calibration.hpp"
#include "mag_sensor.hpp"
#include "mpu6050_spi.hpp"
#include "rc_pulse_decoder.hpp"
#include "stabilization_config.hpp"

namespace rc_vehicle {

// FW-RF8: PublishTelem принимает снимок по const-ссылке — достаточно
// предобъявления (полное определение в control_components.hpp, который сам
// включает этот заголовок — иначе был бы цикл).
struct TelemetrySnapshot;

// LOS-252: тот же приём для PublishDiagnostics — полное определение в
// diagnostics_reporter.hpp, который сам включает этот заголовок.
struct DiagnosticsSnapshot;

// LOS-216: тот же приём для PublishRcLinkEvent — определение в
// rc_link_monitor.hpp.
struct RcLinkEvent;

/**
 * @brief Ошибки инициализации платформы
 */
enum class PlatformError : uint8_t {
  Ok = 0,
  PwmInitFailed,
  RcInitFailed,
  ImuInitFailed,
  TaskCreateFailed,
  CalibLoadFailed,
  CalibSaveFailed,
  FailsafeInitFailed
};

/**
 * @brief Уровни логирования
 */
enum class LogLevel : uint8_t { Info = 0, Warning, Error };

/**
 * @brief Команда управления (RC или WiFi)
 */
struct RcCommand {
  float throttle{0.0f};  ///< Газ [-1..1]
  float steering{0.0f};  ///< Руль [-1..1]
};

/**
 * @brief Абстрактный интерфейс платформы для VehicleControl
 *
 * Предоставляет HAL для доступа к аппаратным ресурсам (PWM, RC, IMU, NVS)
 * и платформенным сервисам (логирование, время, задачи, WebSocket).
 *
 * Реализация предоставляется целевой платформой (ESP32-S3, ESP32-C6, RP2040,
 * STM32).
 *
 * @note Все методы должны быть потокобезопасными, если вызываются из разных
 * задач.
 */
class VehicleControlPlatform {
 public:
  virtual ~VehicleControlPlatform() = default;

  // ─────────────────────────────────────────────────────────────────────────
  // Инициализация
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Инициализация PWM-выходов (throttle, steering)
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> InitPwm() = 0;

  /**
   * @brief Инициализация RC-входов (PWM capture)
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> InitRc() = 0;

  /**
   * @brief Инициализация IMU (SPI, I2C)
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> InitImu() = 0;

  /**
   * @brief Инициализация failsafe
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> InitFailsafe() = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Время
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Текущее время в миллисекундах
   * @return Монотонное время с момента старта системы
   */
  [[nodiscard]] virtual uint32_t GetTimeMs() const noexcept = 0;

  /**
   * @brief Текущее время в микросекундах (для диагностики)
   * @return Монотонное время с момента старта системы
   */
  [[nodiscard]] virtual uint64_t GetTimeUs() const noexcept = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Логирование
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Вывод лог-сообщения
   * @param level Уровень важности
   * @param msg Текст сообщения (UTF-8)
   */
  virtual void Log(LogLevel level, std::string_view msg) const = 0;

  /**
   * @brief Диагностика загрузки ядер (LOS-219/250) — узнать, простаивает ли
   * ядро, на котором висит веб-стек (httpd/WS без core-affinity, WiFi driver
   * task пиннен на core 0), пока control-таск (core 1) перегружен.
   * По умолчанию no-op — реализуется только на ESP32 через
   * uxTaskGetSystemState()/xCoreID; на хосте/симуляторе нет FreeRTOS.
   */
  virtual void LogCoreLoad() const {}

  // ─────────────────────────────────────────────────────────────────────────
  // IMU
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Прочитать данные IMU
   * @return Данные акселерометра и гироскопа, если чтение успешно
   */
  [[nodiscard]] virtual std::optional<ImuData> ReadImu() = 0;

  /**
   * @brief Получить последнее значение WHO_AM_I регистра IMU
   * @return Значение регистра или -1, если не читали
   */
  [[nodiscard]] virtual int GetImuLastWhoAmI() const noexcept = 0;

  /**
   * @brief Перечитать WHO_AM_I и сравнить с найденным при инициализации
   * (LOS-383, периодическая проверка в ImuHandler).
   * @return true — совпадает; false — ошибка SPI или другое значение;
   * std::nullopt — платформа проверку не поддерживает (хост, симулятор).
   */
  [[nodiscard]] virtual std::optional<bool> CheckImuWhoAmI() {
    return std::nullopt;
  }

  // ─────────────────────────────────────────────────────────────────────────
  // Магнитометр (необязательный датчик)
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Инициализация магнитометра (если есть).
   * @return true при успехе, false если датчик отсутствует или не ответил.
   * По умолчанию возвращает false — платформы без магнетометра не обязаны
   * переопределять этот метод.
   */
  virtual bool InitMag() { return false; }

  /**
   * @brief Прочитать данные магнитометра.
   * @return MagData в мГс, если датчик инициализирован и чтение успешно,
   *         иначе nullopt.
   */
  [[nodiscard]] virtual std::optional<MagData> ReadMag() {
    return std::nullopt;
  }

  /**
   * @brief Имя активного магнитометра ("MMC5983MA", "none" и т.п.)
   */
  [[nodiscard]] virtual const char* GetMagSensorName() const noexcept {
    return "none";
  }

  // ─────────────────────────────────────────────────────────────────────────
  // Калибровка IMU
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Загрузить калибровку IMU из энергонезависимой памяти
   * @return Данные калибровки, если найдены и валидны
   */
  [[nodiscard]] virtual std::optional<ImuCalibData> LoadCalib() = 0;

  /**
   * @brief Сохранить калибровку IMU в энергонезависимую память
   * @param data Данные калибровки
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> SaveCalib(
      const ImuCalibData& data) = 0;

  /**
   * @brief Сохранить смещение IMU→CoM в энергонезависимую память
   * @param offset Массив [rx, ry] в метрах
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> SaveComOffset(
      const float offset[2]) = 0;

  /**
   * @brief Загрузить смещение IMU→CoM из энергонезависимой памяти
   * @param offset Массив [rx, ry] для записи
   * @return true если данные найдены и валидны
   */
  [[nodiscard]] virtual bool LoadComOffset(float offset[2]) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Stabilization Config
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Загрузить конфигурацию стабилизации из энергонезависимой памяти
   * @return Конфигурация стабилизации, если найдена и валидна
   */
  [[nodiscard]] virtual std::optional<StabilizationConfig>
  LoadStabilizationConfig() = 0;

  /**
   * @brief Загрузить сохранённую конфигурацию конкретного режима из NVS
   * @param mode Режим, чью конфигурацию загрузить
   * @return Конфигурация режима, если для него сохранена и валидна
   *
   * Используется при переключении режима: вместо хардкод-дефолтов
   * восстанавливается ранее сохранённая пользователем настройка режима
   * (per-mode persistence). Если для режима ничего не сохранено — вернёт
   * std::nullopt, и вызывающий применит дефолты режима.
   */
  [[nodiscard]] virtual std::optional<StabilizationConfig>
  LoadStabilizationConfig(DriveMode mode) = 0;

  /**
   * @brief Сохранить конфигурацию стабилизации в энергонезависимую память
   * @param config Конфигурация стабилизации
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError>
  SaveStabilizationConfig(const StabilizationConfig& config) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // RC Input
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Прочитать команду от RC-приёмника
   * @return Команда управления, если оба канала (throttle, steering) валидны
   */
  [[nodiscard]] virtual std::optional<RcCommand> GetRc() = 0;

  /**
   * @brief Счётчики декодеров RC-входа (LOS-216)
   * @return Счётчики и активность каналов; nullopt, если платформа их не
   * ведёт (тогда причина потери RC в логе — "unknown")
   *
   * Вызывается из control loop с частотой опроса RC — реализация не должна
   * блокироваться дольше короткой критической секции.
   */
  [[nodiscard]] virtual std::optional<RcInputStats> GetRcStats() {
    return std::nullopt;
  }

  // Boot-only policy. Operator commands are one-shot and local.
  virtual protection::Profile ProtectionProfile() const noexcept { return {}; }
  virtual protection::Operator TakeProtectionAction() noexcept { return {}; }
  virtual DriveSpeedProfile GetDriveSpeedProfile() const noexcept { return {}; }

  /**
   * @brief Последняя телеметрия ESC (LOS-19)
   * @return Снимок с age_ms; nullopt, если у ESC нет телеметрии (профиль
   * brushed_pwm) или ответов давно не было
   *
   * Вызывается из control loop — реализация отдаёт копию, сохранённую
   * фоновой задачей опроса, под короткой критической секцией.
   */
  [[nodiscard]] virtual std::optional<EscTelemetry> GetEscTelemetry(
      EnergySnapshot&) {
    return std::nullopt;
  }

  /**
   * @brief Сообщить о переходе RC-связи (потеря / восстановление, LOS-216)
   * @param evt POD-событие от RcLinkMonitor
   *
   * Вызывается из control loop только на переходах (не чаще раза в секунду).
   * Как PublishDiagnostics: реализация только ставит событие в очередь, а
   * FormatRcLinkEvent() и печать в serial — вне горячего 500 Гц пути.
   */
  virtual void PublishRcLinkEvent(const RcLinkEvent& evt) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // PWM Output
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Установить PWM-выходы
   * @param throttle Газ, нормализованный [-1..1]
   * @param steering Руль, нормализованный [-1..1]
   */
  virtual void SetPwm(float throttle, float steering) noexcept = 0;

  /**
   * @brief Установить нейтральное положение (failsafe)
   */
  virtual void SetPwmNeutral() noexcept = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Failsafe
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Обновить состояние failsafe
   * @param rc_active RC-приёмник активен
   * @param wifi_active Wi-Fi команды активны
   * @return true, если failsafe активен (нет управления)
   */
  [[nodiscard]] virtual bool FailsafeUpdate(bool rc_active,
                                            bool wifi_active) = 0;

  /**
   * @brief Проверить, активен ли failsafe
   * @return true, если failsafe активен
   */
  [[nodiscard]] virtual bool FailsafeIsActive() const noexcept = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // WebSocket (только для ESP32)
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Получить количество подключённых WebSocket-клиентов
   * @return Количество клиентов (0 для платформ без WebSocket)
   */
  [[nodiscard]] virtual unsigned GetWebSocketClientCount() const noexcept = 0;

  /**
   * @brief Опубликовать снимок телеметрии (FW-RF8)
   * @param snap POD-снимок состояния
   *
   * Вызывается из control loop. Реализация должна только поставить снимок в
   * очередь (без аллокаций/блокировок) — построение JSON и отправка по WS
   * выполняются в отдельной задаче телеметрии вне горячего 500 Гц пути.
   */
  virtual void PublishTelem(const TelemetrySnapshot& snap) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Диагностика (LOS-252)
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Опубликовать снимок диагностики (loop Hz, IMU, EKF)
   * @param snap POD-снимок состояния
   *
   * Вызывается из control loop раз в DiagnosticsConfig::kIntervalMs.
   * Реализация должна только поставить снимок в очередь (без
   * аллокаций/блокировок) — форматирование строк и LogCoreLoad() (обход
   * FreeRTOS-задач) выполняются в отдельной задаче вне горячего 500 Гц пути,
   * как у PublishTelem.
   */
  virtual void PublishDiagnostics(const DiagnosticsSnapshot& snap) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Wi-Fi команды (только для ESP32)
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Попытаться получить команду из очереди Wi-Fi (неблокирующе)
   * @return Команда, если была в очереди
   */
  [[nodiscard]] virtual std::optional<RcCommand> TryReceiveWifiCommand() = 0;

  /**
   * @brief Поставить команду в очередь Wi-Fi (вызов из потока WebSocket)
   * @param throttle Газ [-1..1]
   * @param steering Руль [-1..1]
   */
  virtual void SendWifiCommand(float throttle, float steering) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Задачи и синхронизация
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Создать задачу control loop
   * @param entry Функция-точка входа задачи
   * @param arg Аргумент для передачи в entry
   * @return void on success or PlatformError on failure
   */
  [[nodiscard]] virtual std::expected<void, PlatformError> CreateTask(
      void (*entry)(void*), void* arg) = 0;

  /**
   * @brief Задержка до следующего тика (для периодических задач)
   * @param period_ms Период в миллисекундах от предыдущего пробуждения
   */
  virtual void DelayUntilNextTick(uint32_t period_ms) = 0;

  // ─────────────────────────────────────────────────────────────────────────
  // Калибровка магнитометра (NVS)
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Сохранить калибровку магнитометра в NVS.
   * @param data Данные калибровки
   * @return true при успехе
   */
  virtual bool SaveMagCalib(const MagCalibData& data) {
    (void)data;
    return false;
  }

  /**
   * @brief Загрузить калибровку магнитометра из NVS.
   * @param data Выходные данные калибровки
   * @return true при успехе
   */
  virtual bool LoadMagCalib(MagCalibData& data) {
    (void)data;
    return false;
  }

  /**
   * @brief Удалить калибровку магнитометра из NVS.
   * @return true при успехе
   */
  virtual bool EraseMagCalib() { return false; }

  // ─────────────────────────────────────────────────────────────────────────
  // Watchdog
  // ─────────────────────────────────────────────────────────────────────────

  /**
   * @brief Зарегистрировать текущую задачу в Task WDT
   *
   * Вызывается один раз при старте control loop. После регистрации
   * задача должна периодически вызывать FeedTaskWdt(), иначе WDT
   * перезагрузит устройство.
   */
  virtual void RegisterTaskWdt() {}

  /**
   * @brief Сбросить таймер Task WDT (кормить watchdog)
   *
   * Вызывается каждую итерацию control loop.
   */
  virtual void FeedTaskWdt() noexcept {}
};

}  // namespace rc_vehicle
