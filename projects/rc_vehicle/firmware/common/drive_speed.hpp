#pragma once

#include <cstdint>
#include <optional>
#include <string_view>

#include "esc_telemetry.hpp"
#include "vehicle_ekf.hpp"

namespace rc_vehicle {

enum class SpeedMode : uint8_t { Off, Shadow, Fused };
enum class SpeedSource : uint8_t { Predict, Motor, Rotor, Backup };
enum class SpeedReason : uint8_t {
  Off,
  Accepted,
  Missing,
  Duplicate,
  Stale,
  Fault,
  Profile,
  Outlier,
  Slip,
  Order,
  LowRpm,
  Acquiring,
  Paused
};

// Immutable companion to a LOS-594 revision. Strings have static lifetime.
// Deliberately independent of the NVS PWM blob and throttle inversion.
struct DriveSpeedProfile {
  uint8_t version{1};
  bool enabled{false};
  SpeedMode mode{SpeedMode::Off};
  std::string_view vehicle_id{};
  std::string_view revision{};
  std::string_view calibration{};
  int pole_pairs{};
  float gear_ratio{};
  float radius_m{};
  int sign{};
  bool confirmed{false};

  bool operator==(const DriveSpeedProfile&) const = default;
  [[nodiscard]] bool Valid() const noexcept;
  [[nodiscard]] float Speed(float erpm) const noexcept;
};

// Binary log v3, also used in the WS snapshot. Hold the last frame decision
// across duplicate ticks so a 100 Hz logger sees each 50 Hz decision.
struct DriveSpeedLog {
  uint32_t sequence{}, rx_ms{}, age_ms{}, rtt_us{};
  float drive{}, predicted{}, corrected{}, vy{}, motor{}, variance{},
      innovation{}, nis{};
  uint32_t received{}, accepted{}, rejected{};
  SpeedMode mode{};
  SpeedSource source{};
  SpeedReason reason{}, tick{};
};
static_assert(sizeof(DriveSpeedLog) == 64);

struct DriveSpeedInput {
  DriveSpeedProfile profile{};
  std::optional<EscTelemetry> esc{};
};

class DriveSpeedFusion {
 public:
  // Keep the frame watermark even when the EKF reference changes.
  void Reset() noexcept;
  void Pause(const DriveSpeedInput& input, bool imu_gap = false) noexcept;
  [[nodiscard]] bool Moving(const DriveSpeedInput& input) const noexcept;
  void Update(VehicleEkf& ekf, const DriveSpeedInput& input, float motor,
              float motor_r, bool motor_active, float accel, float steering,
              bool sliding, uint32_t dt_ms) noexcept;
  [[nodiscard]] const DriveSpeedLog& Log() const noexcept { return log_; }

 private:
  SpeedReason Observe(const EscTelemetry& frame, float accel, float steering,
                      bool sliding, const VehicleEkf& ekf) noexcept;
  void RecordFrame(const EscTelemetry& frame) noexcept;
  bool NewFrame(const EscTelemetry& frame) noexcept;
  DriveSpeedLog log_{};
  DriveSpeedProfile profile_{};
  uint64_t last_rx_{};
  uint32_t sequence_{}, session_{};
  uint32_t silence_ms_{};
  float previous_drive_{}, imu_delta_{}, last_good_{};
  unsigned stable_{}, consistent_{};
  bool tracking_{}, have_previous_{}, slip_{}, drift_{};
};
}  // namespace rc_vehicle
