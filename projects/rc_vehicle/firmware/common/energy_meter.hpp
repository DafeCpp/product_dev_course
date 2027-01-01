#pragma once
#include <optional>
#include <string_view>

#include "esc_telemetry.hpp"

namespace rc_vehicle {
enum class Chemistry { LiPo, LiHV };
enum class Origin { Label, Measured, Synthetic };
struct OcvPoint {
  float soc, volts;
};  // Usable fraction, whole pack
struct PackProfile {
  uint32_t id{}, revision{};
  Chemistry chemistry{};
  uint8_t cells{};
  float nominal_ah{}, usable_ah{}, ohm{}, aux_a{}, eta{}, eta_uncertainty{};
  float rest_a{}, rest_s{}, stable_v{};
  std::array<OcvPoint, 12> curve{};
  unsigned count{};
  Origin origin{};
  bool aux_known{}, calibrated{};
  std::string_view conditions{}, source{}, date{};
  bool Valid() const noexcept;
  float Voltage(float soc) const noexcept;
  std::optional<float> FromRest(float v) const noexcept;
  float ReserveWh(float soc) const noexcept;
};
enum class SocSource : uint8_t { Unknown, Confirmed, Rest };
enum class EnergyQuality : uint8_t { None, Trip, Estimate, Calibrated, Stale };
enum class EnergyReason : uint8_t {
  Start,
  Ok,
  Gap,
  Restart,
  Counter,
  Invalid,
  Timeout,
  Reset,
  Swap,
  End
};
enum EnergyFlag : uint8_t {
  Electrical = 1,
  Fet = 2,
  MotorSensor = 4,
  MotorTemp = 8,
  SocKnown = 16,
  Outside = 32,
  AuxKnown = 64,
  Incomplete = 128
};

// v4 log suffix. Explicit 32-bit words keep ESP and host layouts identical.
struct EnergyLog {
  uint32_t session{}, rx_lo{}, rx_hi{};
  int32_t tacho{}, tacho_abs{};
  float id_a{}, iq_a{}, motor_c{};
  std::array<int32_t, 4> ticks{};
  uint32_t pack{}, revision{}, trip{}, segment{};
  float watts{}, out_ah{}, in_ah{}, out_wh{}, in_wh{}, soc{}, reserve_wh{},
      sag_v{};
  float covered_s{}, missing_s{};
  uint8_t version{1}, flags{}, quality{}, reason{};
  std::array<float, 4> esc_delta{};
  uint32_t boot{};
  float remaining_ah{};
  uint8_t origin{}, calibrated{}, soc_source{}, reserved{};
};
static_assert(sizeof(EnergyLog) == 136);
struct EnergySnapshot {
  EnergyLog log{};
  float min_v{}, peak_w{}, return_w{}, mean_w{}, minutes{};
  uint32_t min_ms{}, age_ms{};
  bool active{};
};
class EnergyMeter {
 public:
  // Profiles are immutable and must outlive the session.
  bool Start(uint64_t now, const PackProfile* pack = nullptr,
             std::optional<float> initial = {}) noexcept;
  void End(uint64_t now) noexcept;
  void ResetTrip(uint64_t now) noexcept;
  // A null frame means a failed UART poll, not an intermediate control tick.
  void Update(uint64_t now, const EscTelemetry* frame) noexcept;
  const EnergySnapshot& Snapshot() const noexcept { return out_; }

 private:
  void Publish(uint64_t now) noexcept;
  void Rest(const EscTelemetry& f, float current) noexcept;
  void Break(EnergyReason reason) noexcept;
  const PackProfile* pack_{};
  EnergySnapshot out_{};
  EscTelemetry last_{};
  uint64_t start_{}, covered_{}, rest_start_{}, steady_start_{};
  uint32_t trip_{};
  SocSource source_{};
  double soc_{}, flow_[4]{}, steady_w_us_{};
  std::array<int64_t, 4> delta_{};
  float rest_min_{}, rest_max_{}, steady_w_{};
  bool known_{}, continuous_{}, running_{}, outside_{}, incomplete_{},
      rest_done_{};
};
}  // namespace rc_vehicle
