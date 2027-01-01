#pragma once
#include <cstdint>
#include <optional>
#include <string>
#include <type_traits>

#include "config.hpp"
#include "energy_meter.hpp"
#include "esc_telemetry.hpp"
#include "imu_calibration.hpp"
#include "lpf_butterworth.hpp"
#include "madgwick_filter.hpp"
#include "mag_calibration.hpp"
#include "mag_sensor.hpp"
#include "vehicle_control_platform.hpp"
#include "vehicle_ekf.hpp"

namespace rc_vehicle {

/**
 * @brief Базовый интерфейс для компонентов control loop
 *
 * Каждый компонент отвечает за одну область функциональности
 * (RC input, Wi-Fi команды, IMU, телеметрия) и обновляется периодически.
 */
class ControlComponent {
 public:
  virtual ~ControlComponent() = default;

  /**
   * @brief Обновить состояние компонента
   * @param now_ms Текущее время в миллисекундах
   * @param dt_ms Время с последнего обновления в миллисекундах
   */
  virtual void Update(uint32_t now_ms, uint32_t dt_ms) = 0;
};

// ═════════════════════════════════════════════════════════════════════════
// RC Input Handler
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Обработчик RC-входа
 *
 * Опрашивает RC-приёмник с заданной частотой и предоставляет
 * последнюю валидную команду управления.
 */
class RcInputHandler : public ControlComponent {
 public:
  /**
   * @brief Конструктор
   * @param platform Платформа для доступа к RC-входу
   * @param poll_interval_ms Интервал опроса в миллисекундах (по умолчанию 20 ms
   * = 50 Hz)
   */
  explicit RcInputHandler(VehicleControlPlatform& platform,
                          uint32_t poll_interval_ms = 20)
      : platform_(platform), poll_interval_ms_(poll_interval_ms) {}

  void Update(uint32_t now_ms, uint32_t dt_ms) override;

  /**
   * @brief Проверить, активен ли RC-вход
   * @return true, если получены валидные сигналы
   */
  [[nodiscard]] bool IsActive() const noexcept { return active_; }

  /**
   * @brief Получить последнюю команду
   * @return Команда управления, если RC активен
   */
  [[nodiscard]] std::optional<RcCommand> GetCommand() const {
    return active_ ? last_command_ : std::nullopt;
  }

  /**
   * @brief Счётчики декодеров RC на последнем опросе (LOS-216)
   * @return nullopt, если платформа их не ведёт
   */
  [[nodiscard]] const std::optional<RcInputStats>& GetStats() const noexcept {
    return stats_;
  }

 private:
  VehicleControlPlatform& platform_;
  uint32_t poll_interval_ms_;
  uint32_t last_poll_ms_{0};
  bool active_{false};
  std::optional<RcCommand> last_command_;
  std::optional<RcInputStats> stats_;
};

// ═════════════════════════════════════════════════════════════════════════
// Wi-Fi Command Handler
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Обработчик Wi-Fi команд
 *
 * Получает команды из очереди WebSocket и отслеживает их актуальность
 * (команды старше timeout_ms считаются устаревшими).
 */
class WifiCommandHandler : public ControlComponent {
 public:
  /**
   * @brief Конструктор
   * @param platform Платформа для доступа к Wi-Fi командам
   * @param timeout_ms Таймаут актуальности команды (по умолчанию 500 ms)
   */
  explicit WifiCommandHandler(VehicleControlPlatform& platform,
                              uint32_t timeout_ms = 500)
      : platform_(platform), timeout_ms_(timeout_ms) {}

  void Update(uint32_t now_ms, uint32_t dt_ms) override;

  /**
   * @brief Проверить, активны ли Wi-Fi команды
   * @return true, если команда получена недавно (в пределах timeout)
   */
  [[nodiscard]] bool IsActive() const noexcept { return active_; }

  /**
   * @brief Получить последнюю команду
   * @return Команда управления, если Wi-Fi активен
   */
  [[nodiscard]] std::optional<RcCommand> GetCommand() const {
    return active_ ? last_command_ : std::nullopt;
  }

 private:
  VehicleControlPlatform& platform_;
  uint32_t timeout_ms_;
  uint32_t last_cmd_ms_{0};
  bool active_{false};
  std::optional<RcCommand> last_command_;
};

// ═════════════════════════════════════════════════════════════════════════
// IMU Handler (ImuCalibration, MadgwickFilter — из imu_calibration.hpp,
// madgwick_filter.hpp, глобальный namespace)
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Обработчик IMU
 *
 * Читает данные IMU с заданной частотой, применяет калибровку
 * и обновляет фильтр ориентации. Gyro Z фильтруется LPF Butterworth 2-го
 * порядка для последующего использования в ПИД контроля рыскания.
 */
class TelemetryEventLog;

/**
 * @brief Счётчики ошибок чтения IMU с момента старта (LOS-383).
 *
 * Пропущенный семпл — тик чтения, на котором ImuHandler не получил годных
 * данных: ReadImu() вернул ошибку (SPI, «пустая шина») или семпл содержит
 * NaN/Inf. Насыщение отдельной оси ошибкой не считается: при ±2 g удар о
 * кочку законно упирает акселерометр в предел.
 */
struct ImuReadStats {
  uint32_t failed_reads{0};       ///< ReadImu() вернул nullopt
  uint32_t invalid_samples{0};    ///< Семпл с NaN/Inf, отброшен
  uint32_t whoami_mismatches{0};  ///< Периодическая проверка WHO_AM_I не прошла
  uint32_t consecutive_misses{0};      ///< Текущая серия пропусков подряд
  uint32_t max_consecutive_misses{0};  ///< Самая длинная серия с момента старта

  [[nodiscard]] uint32_t MissedSamples() const noexcept {
    return failed_reads + invalid_samples;
  }
  [[nodiscard]] uint32_t TotalErrors() const noexcept {
    return MissedSamples() + whoami_mismatches;
  }
};

class ImuHandler : public ControlComponent {
 public:
  /**
   * @brief Конструктор
   * @param platform Платформа для доступа к IMU
   * @param calib Калибровка IMU
   * @param filter Фильтр Madgwick для ориентации
   * @param read_interval_ms Интервал чтения в миллисекундах (по умолчанию 2 ms
   * = 500 Hz)
   */
  ImuHandler(VehicleControlPlatform& platform, ImuCalibration& calib,
             MadgwickFilter& filter, uint32_t read_interval_ms = 2)
      : platform_(platform),
        calib_(calib),
        filter_(filter),
        read_interval_ms_(read_interval_ms) {
    const float fs_hz = 1000.f / static_cast<float>(read_interval_ms_);
    lpf_gyro_z_.SetParams(config::LpfConfig::kDefaultCutoffHz, fs_hz);
  }

  void Update(uint32_t now_ms, uint32_t dt_ms) override;

  /**
   * @brief Установить частоту среза LPF для gyro Z
   * @param cutoff_hz Частота среза в Hz (5-100)
   */
  void SetLpfCutoff(float cutoff_hz);

  /**
   * @brief Получить последние данные IMU
   * @return Данные акселерометра и гироскопа
   */
  [[nodiscard]] const ImuData& GetData() const noexcept { return data_; }

  /** Счётчики ошибок чтения IMU с момента старта (LOS-383). */
  [[nodiscard]] const ImuReadStats& GetReadStats() const noexcept {
    return read_stats_;
  }

  /**
   * @brief Журнал событий для периодического ImuReadStats (не владеет).
   * nullptr — событие не пишется, счётчики всё равно ведутся.
   */
  void SetEventLog(TelemetryEventLog* log) noexcept { event_log_ = log; }

  /**
   * @brief Отфильтрованная угловая скорость по оси Z (dps), LPF Butterworth
   * 2-го порядка.
   * @return Значение после калибровки и LPF; 0 если IMU выключен или фильтр не
   * настроен.
   */
  [[nodiscard]] float GetFilteredGyroZ() const noexcept { return filtered_gz_; }

  /**
   * @brief Проверить, включен ли IMU
   * @return true, если IMU инициализирован и работает
   */
  [[nodiscard]] bool IsEnabled() const noexcept { return enabled_; }

  /**
   * @brief Включить/выключить IMU
   * @param enabled Новое состояние
   */
  void SetEnabled(bool enabled) noexcept { enabled_ = enabled; }

  /**
   * @brief Включить/выключить обновление фильтра Madgwick
   * @param enabled false — IMU читается и LPF работает, но Madgwick не
   * обновляется
   */
  void SetMadgwickEnabled(bool enabled) noexcept {
    madgwick_enabled_ = enabled;
  }

  /**
   * @brief Последние данные магнитометра (мГс).
   * Валидны только если mag_enabled() == true.
   */
  [[nodiscard]] const MagData& GetMagData() const noexcept { return mag_data_; }

  /**
   * @brief Доступен ли свежий семпл магнитометра.
   *
   * Это признак присутствия/свежести датчика, не качества поля. Для допуска
   * в heading/Madgwick/EKF дополнительно проверяется IsMagRejected().
   */
  [[nodiscard]] bool IsMagEnabled() const noexcept { return mag_enabled_; }
  [[nodiscard]] bool IsMagRejected() const noexcept {
    return mag_quality_gate_.IsRejected();
  }
  [[nodiscard]] bool IsMagGateActive() const noexcept {
    return mag_quality_gate_.IsActive();
  }
  [[nodiscard]] float GetMagNormMGauss() const noexcept {
    return mag_norm_mgauss_;
  }
  [[nodiscard]] float GetExpectedMagNormMGauss() const noexcept {
    return mag_calib_ && mag_calib_->IsValid()
               ? mag_calib_->GetData().field_strength_mgauss
               : 0.f;
  }
  [[nodiscard]] uint32_t GetMagSampleSequence() const noexcept {
    return mag_sample_sequence_;
  }

  /**
   * @brief Установить объект калибровки магнитометра.
   * @param calib Указатель на MagCalibration (не владеет), nullptr — отключить.
   */
  void SetMagCalibration(MagCalibration* calib) noexcept { mag_calib_ = calib; }

  /**
   * @brief Объявить кэшированный mag-семпл непригодным до следующего чтения.
   *
   * Вызывать при смене калибровки магнитометра (VehicleControlUnified::
   * FinishMagCalibration). mag_calibrated_ хранит вектор, посчитанный СТАРЫМ
   * hard-iron offset, а FeedMadgwick() отдаёт его в UpdateWithMag() на каждом
   * тике — то есть до следующего 100 Гц чтения (≤10 мс) фильтр продолжал бы
   * считать этот вектор свежим и мог бы засеять по нему курс, если в это окно
   * попадёт IMU/Forward-калибровка. Ровно от этого защищает
   * MadgwickFilter::InvalidateYawTrust(), но сам по себе он бессилен: флаг
   * пригодности семпла восстанавливается на следующем же тике (ревью PR #308).
   *
   * Реализовано через тот же mag_enabled_, что и таймаут устаревания: до
   * свежего чтения FeedMadgwick() уходит в 6DOF, который гасит кэш засева
   * каждым тиком.
   */
  void InvalidateMagSample() noexcept { mag_enabled_ = false; }

  /**
   * @brief Tilt-compensated magnetic heading [°, 0=N, 90=E].
   * Обновляется только если IsMagEnabled() && !IsMagRejected().
   */
  [[nodiscard]] float GetHeadingDeg() const noexcept { return heading_deg_; }

  /**
   * @brief Относительный курс [°, -180..180]: Δ = heading_deg_ - heading_ref_.
   * Обновляется только если IsMagEnabled() && !IsMagRejected().
   */
  [[nodiscard]] float GetRelativeHeadingDeg() const noexcept;

  /**
   * @brief Сбросить опорный курс.
   * При следующем Update() с валидным магнитометром heading_ref_ запишет
   * текущий heading_deg_.
   */
  void ResetHeadingRef() noexcept { heading_ref_set_ = false; }

#ifdef RC_PROFILE_LOOP
  /**
   * @brief Диагностика LOS-219/250: раздельные тайминги внутри Update() —
   * "spi" (только platform_.ReadImu(), даже при неудаче) vs "rest"
   * (калибровка/LPF/mag/Madgwick/vehicle-frame). Проверка гипотезы, что IMU
   * SPI-чтение — основной вклад в "comp"-стадию профайлера control loop
   * (PR #297): 6 отдельных 3-байтных транзакций на 6 осей (mpu6050_spi.cpp)
   * вместо одной burst-транзакции.
   */
  [[nodiscard]] uint64_t GetProfSpiUs() const noexcept { return prof_spi_us_; }
  [[nodiscard]] uint64_t GetProfSpiMaxUs() const noexcept {
    return prof_spi_max_us_;
  }
  [[nodiscard]] uint64_t GetProfRestUs() const noexcept {
    return prof_rest_us_;
  }
  [[nodiscard]] uint64_t GetProfRestMaxUs() const noexcept {
    return prof_rest_max_us_;
  }
  /**
   * @brief Только platform_.ReadMag() (раз в kMagReadIntervalMs=10мс, т.е.
   * каждый 5-й вызов Update()) — проверка гипотезы, что скачок rest_max
   * (~2.6x от rest_avg) вызван именно I2C/SPI-транзакцией магнетометра,
   * а не Madgwick/калибровкой. Комментарий в .cpp оценивал ~350 мкс —
   * здесь измеряем фактически.
   */
  [[nodiscard]] uint64_t GetProfMagUs() const noexcept { return prof_mag_us_; }
  [[nodiscard]] uint64_t GetProfMagMaxUs() const noexcept {
    return prof_mag_max_us_;
  }
  /** Сбросить накопленные тайминги (вызывается из EmitProfile()). */
  void ResetProfileStats() noexcept {
    prof_spi_us_ = 0;
    prof_spi_max_us_ = 0;
    prof_rest_us_ = 0;
    prof_rest_max_us_ = 0;
    prof_mag_us_ = 0;
    prof_mag_max_us_ = 0;
  }
#endif

 private:
  /// Синхронизировать LPF с осью vehicle Z до обработки текущего семпла.
  void UpdateYawRateAxis();
  /// Опорная СК фильтра — обновляется при смене состояния калибровки
  void UpdateVehicleFrame();
  /// Чтение mag (100 Гц), калибровка, PCA-heading, опорный курс
  void UpdateMagAndHeading(uint32_t now_ms);
  /// Heading через проекцию на калибровочную плоскость (PCA)
  [[nodiscard]] float ComputePcaHeadingDeg(const MagData& mag_cal) const;
  /// Шаг Madgwick: 9DOF при принятом mag, иначе 6DOF
  void FeedMadgwick(float raw_ax, float raw_ay, float raw_az, float dt_sec);
  /// Учесть пропуск семпла в счётчиках серий (LOS-383)
  void CountMissedSample() noexcept;
  /// Перепроверка WHO_AM_I раз в kWhoAmICheckIntervalMs (LOS-383)
  void MaybeCheckWhoAmI(uint32_t now_ms);
  /// Событие ImuReadStats раз в kReadStatsEventIntervalMs (LOS-383)
  void MaybePushReadStatsEvent(uint32_t now_ms);

  VehicleControlPlatform& platform_;
  ImuCalibration& calib_;
  MadgwickFilter& filter_;
  uint32_t read_interval_ms_;
  uint32_t last_read_ms_{0};
  bool first_read_{true};
  ImuData data_{};
  bool enabled_{false};
  bool madgwick_enabled_{true};
  LpfButterworth2 lpf_gyro_z_{};
  float filtered_gz_{0.f};
  float yaw_rate_axis_[3]{0.f, 0.f, 1.f};
  bool yaw_rate_axis_initialized_{false};
  bool veh_frame_set_{false};  ///< Vehicle frame уже передан в фильтр

  // Ошибки чтения IMU (LOS-383)
  ImuReadStats read_stats_{};
  TelemetryEventLog* event_log_{nullptr};
  bool whoami_check_started_{false};
  uint32_t last_whoami_check_ms_{0};
  bool stats_period_started_{false};
  uint32_t stats_period_start_ms_{0};
  uint32_t stats_period_missed_base_{0};  ///< MissedSamples() на начало периода
  uint32_t stats_period_whoami_base_{0};
  uint32_t stats_period_max_run_{0};  ///< Самая длинная серия за период

  // Магнетометр (опционален)
  MagData mag_data_{};
  MagData mag_calibrated_{};  ///< Последний семпл после Apply() калибровки
  MagQualityGate mag_quality_gate_{};
  float mag_norm_mgauss_{0.f};
  uint32_t mag_sample_sequence_{0};  ///< Растёт только для принятых семплов
  bool mag_enabled_{false};
  uint32_t last_mag_read_ms_{0};
  uint32_t last_mag_success_ms_{0};
  static constexpr uint32_t kMagReadIntervalMs = 10;  ///< 100 Hz
  // Если магнетометр не отвечает дольше этого времени — считаем данные
  // невалидными и откатываемся в 6DOF (review r3629660991, LOS-229): иначе
  // FeedMadgwick кормил бы UpdateWithMag замороженным mag_calibrated_ сколько
  // угодно долго, а сам MadgwickFilter не может определить, что семпл устарел.
  static constexpr uint32_t kMagStaleTimeoutMs = 250;

  // Калибровка магнитометра (не владеет)
  MagCalibration* mag_calib_{nullptr};

  // Tilt-compensated heading [°]
  float heading_deg_{0.f};

  // Относительный курс
  float heading_ref_{0.f};  ///< Опорное значение курса [°]
  bool heading_ref_set_{false};

#ifdef RC_PROFILE_LOOP
  uint64_t prof_spi_us_{0};
  uint64_t prof_spi_max_us_{0};
  uint64_t prof_rest_us_{0};
  uint64_t prof_rest_max_us_{0};
  uint64_t prof_mag_us_{0};
  uint64_t prof_mag_max_us_{0};
#endif
};

// ═════════════════════════════════════════════════════════════════════════
// SensorSnapshot — атомарный снимок состояния датчиков
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Атомарный снимок состояния всех датчиков за одну итерацию control loop
 *
 * Собирается один раз после Update() всех компонентов и используется
 * во всех последующих этапах итерации. Предотвращает многократные вызовы
 * IsActive()/GetData()/GetFilteredGyroZ() и гарантирует согласованность данных.
 */
struct SensorSnapshot {
  // RC input
  bool rc_active{false};
  std::optional<RcCommand> rc_cmd;
  std::optional<RcInputStats> rc_stats;  ///< Счётчики декодеров (LOS-216)

  // Wi-Fi
  bool wifi_active{false};
  std::optional<RcCommand> wifi_cmd;

  // IMU
  bool imu_enabled{false};
  ImuData imu_data{};       ///< Bias-corrected данные в СК датчика
  float filtered_gz{0.0f};  ///< Gyro Z в СК машины после LPF [dps]

  // Магнетометр
  bool mag_enabled{false};
  bool mag_rejected{false};
  bool mag_gate_active{false};
  MagData mag_data{};
  float mag_norm_mgauss{0.f};
  float expected_mag_norm_mgauss{0.f};
  uint32_t mag_sample_sequence{0};
  float heading_deg{0.f};      ///< Tilt-compensated heading [°, 0=N, 90=E]
  float heading_rel_deg{0.f};  ///< Относительный курс [°, -180..180]
};

// ═════════════════════════════════════════════════════════════════════════
// TelemetrySnapshot
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Снимок данных для телеметрии
 *
 * Заполняется в ControlTaskLoop() и передаётся в
 * TelemetryHandler::SendTelemetry(), устраняя прямые зависимости от отдельных
 * компонентов.
 */
struct TelemetrySnapshot {
  // Link status
  bool rc_ok{false};
  bool wifi_ok{false};
  bool failsafe{false};  ///< Снимок failsafe (FW-RF8: чтобы JSON строился вне
                         ///< control loop, без обращения к платформе)
  // Диагностика RC-входа (LOS-216): счётчики декодеров и число потерь связи
  bool rc_stats_available{false};
  RcInputStats rc_stats{};
  uint32_t rc_loss_count{0};

  // IMU
  bool imu_enabled{false};
  ImuData imu_data{};
  float filtered_gz{0.0f};
  float forward_accel{0.0f};
  float pitch_deg{0.0f};
  float roll_deg{0.0f};
  float yaw_deg{0.0f};

  // Магнетометр
  bool mag_enabled{false};
  bool mag_rejected{false};
  bool mag_gate_active{false};
  MagData mag_data{};
  float mag_norm_mgauss{0.f};
  float expected_mag_norm_mgauss{0.f};
  float heading_deg{0.f};      ///< Tilt-compensated heading [°, 0=N, 90=E]
  float heading_rel_deg{0.f};  ///< Относительный курс [°, -180..180]

  // Calibration
  CalibStatus calib_status{CalibStatus::Idle};
  int calib_stage{0};
  bool calib_valid{false};
  ImuCalibData calib_data{};

  // EKF (имеет смысл только при imu_enabled)
  bool ekf_available{false};
  float ekf_vx{0.0f};
  float ekf_vy{0.0f};
  float ekf_yaw_rate{0.0f};
  float ekf_slip_deg{0.0f};
  float ekf_speed_ms{0.0f};
  ZuptStatus ekf_zupt_status{ZuptStatus::NotEvaluated};

  // Oversteer (имеет смысл только при imu_enabled)
  bool oversteer_available{false};
  bool oversteer_active{false};

  // Kids Mode
  bool kids_mode_active{false};
  bool kids_anti_spin_active{false};
  bool kids_wheelspin_active{false};  // anti-spin по пробуксовке (LOS-385)
  float kids_wheel_slip_ratio{0.0f};
  bool kids_grip_steer_limit_active{false};  // руль по сцеплению (LOS-378)
  bool kids_accel_limit_active{false};
  bool kids_speed_limit_active{false};
  bool kids_limiters_enabled{false};
  float kids_throttle_limit{0.0f};

  // RC input (сырые значения с пульта, до стабилизации)
  float rc_throttle{0.0f};
  float rc_steering{0.0f};

  // Actuators (applied, после стабилизации/trim/slew rate)
  float throttle{0.0f};
  float steering{0.0f};

  // Commanded (до trim/slew rate, после стабилизации)
  float cmd_throttle{0.0f};
  float cmd_steering{0.0f};

  // EKF covariance (для оценки качества фильтра)
  float ekf_vx_var{0.0f};
  float ekf_vy_var{0.0f};
  float ekf_r_var{0.0f};

  // Мотор-модель + guard расходимости (LOS-233)
  float ekf_speed_meas{0.0f};  ///< Ожидаемая скорость мотор-модели [м/с]
  bool ekf_diverged{false};    ///< Сработал ли guard на расходимость
  /// yaw rate разошёлся с рулём, vy не гасится (LOS-378)
  bool ekf_grip_lost{false};

  // Телеметрия ESC (LOS-19): только у ESC с обратной связью (VESC по UART)
  DriveSpeedLog drive{};
  EnergySnapshot energy{};
  protection::Log guard{};
  bool esc_available{false};
  EscTelemetry esc{};

  // Uptime (ms since boot, for reboot diagnostics)
  uint32_t uptime_ms{0};
};

// FW-RF8: снапшот публикуется в очередь control loop'ом и копируется в задачу
// телеметрии (FreeRTOS xQueueOverwrite = memcpy), поэтому должен быть POD без
// динамики и фиксированного размера. Этот static_assert ловит регресс, если
// кто-то добавит в снапшот std::string/указатель и т.п.
static_assert(std::is_trivially_copyable_v<TelemetrySnapshot>,
              "TelemetrySnapshot must stay trivially copyable for queue copy");

/**
 * @brief Построить JSON-строку телеметрии из снимка (чистая функция).
 *
 * Не зависит от платформы и потока — вызывается в задаче телеметрии (вне
 * control loop), что исключает heap-аллокации cJSON в горячем 500 Гц пути.
 * Все нужные данные (включая failsafe) берутся из снимка.
 */
[[nodiscard]] std::string BuildTelemJson(const TelemetrySnapshot& snap);

// ═════════════════════════════════════════════════════════════════════════
// Telemetry Handler
// ═════════════════════════════════════════════════════════════════════════

/**
 * @brief Обработчик телеметрии
 *
 * Получает снимок данных (TelemetrySnapshot) и отправляет телеметрию
 * по WebSocket с заданной частотой.
 *
 * Не наследует ControlComponent — использует собственный интерфейс
 * SendTelemetry() вместо Update(now, dt).
 */
class TelemetryHandler {
 public:
  /**
   * @brief Конструктор
   * @param platform Платформа для отправки телеметрии
   * @param send_interval_ms Интервал отправки в миллисекундах (по умолчанию 50
   * ms = 20 Hz)
   */
  TelemetryHandler(VehicleControlPlatform& platform,
                   uint32_t send_interval_ms = 50)
      : platform_(platform), send_interval_ms_(send_interval_ms) {}

  /**
   * @brief Опубликовать телеметрию с переданным снимком данных
   * @param now_ms Текущее время в миллисекундах
   * @param snap Снимок данных телеметрии
   *
   * FW-RF8: только гейт по частоте + публикация POD-снимка в очередь платформы
   * (PublishTelem). Построение JSON НЕ делается здесь — оно переехало в задачу
   * телеметрии, чтобы control loop не платил за cJSON heap-аллокации.
   */
  void SendTelemetry(uint32_t now_ms, const TelemetrySnapshot& snap);

 private:
  VehicleControlPlatform& platform_;
  uint32_t send_interval_ms_;
  uint32_t last_send_ms_{0};
};

}  // namespace rc_vehicle
