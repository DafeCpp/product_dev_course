#pragma once

#include <array>
#include <optional>

#include "energy_meter.hpp"
#include "motor_config.hpp"

namespace rc_vehicle::protection {

enum class Mode : uint8_t { Off, Shadow, Active };
enum class State : uint8_t {
  Disarmed,
  Normal,
  Warning,
  Derated,
  Inhibited,
  Latched
};
enum class Action : uint8_t { None, Arm, Reset };
enum class Map : uint8_t { Unknown, Bidirectional, BrakeOnly };
enum Reason : uint32_t {
  FetHot = 1,
  MotorHot = 2,
  LowV = 4,
  HighV = 8,
  InputA = 16,
  MotorA = 32,
  Power = 64,
  ForwardRpm = 128,
  ReverseRpm = 256,
  Charge = 512,
  EscFault = 1024,
  Invalid = 2048,
  Waiting = 4096,
  Stale = 8192,
  Lost = 16384,
  Restart = 32768,
  Stall = 65536,
  WrongWay = 131072,
  Link = 262144,
  Configuration = 524288,
  PackChanged = 1048576,
  LowSoc = 2097152,
  Storage = 4194304,
  Rising = 8388608,
  Missed = 16777216
};

// All channels in SI except temperature (C) and electrical rpm.
// LowV uses descending thresholds. Values for reverse rpm and charge
// current are positive magnitudes after selecting the negative half-axis.
struct Band {
  float clear, warn, start, stop;
  uint32_t delay_ms;
};
struct Profile {
  Mode mode{};
  Map map{};
  MotorConfig motor{};
  uint32_t revision{}, chassis{}, drive{}, pack{}, battery{};
  bool verified{}, require_motor{}, journal_ready{}, restore_latch{};
  std::array<Band, 9> bands{};
  float charge_a{}, stall_a{}, stall_erpm{}, trend_c_s{};
  uint32_t suspect_ms{}, degraded_ms{}, timeout_ms{}, neutral_ms{},
      recovery_ms{}, stall_ms{}, reverse_ms{};
  bool Valid() const noexcept;
};
// Synthetic fixture. Never selected as active by a board.
Profile Bench(MotorConfig motor) noexcept;
struct Operator {
  Action action{};
  bool
      stationary{};  // Independent confirmation, never derived from eRPM alone.
};
struct Input {
  uint32_t now{};
  const EscTelemetry* esc{};
  const EnergyLog& energy;
  float intent{}, requested{}, applied{};
  bool source{}, failsafe{};
  Operator op{};
};

// v5 suffix. Keep 32-bit words even on 64-bit replay hosts.
struct Log {
  uint32_t revision{}, reasons{}, first{}, worst{}, age{}, sequence{}, trips{},
      first_ms{};
  float intent{}, before{}, after{}, forward{}, reverse{}, measured{},
      threshold{};
  uint32_t pulse{}, neutral_ms{}, suspect_ms{};
  Mode mode{};
  State state{};
  uint8_t fault{}, flags{};
  uint32_t channel{};
};
static_assert(sizeof(Log) == 80);
enum Flag : uint8_t {
  BrakeAllowed = 1,
  Thermistor = 2,
  Ready = 4,
  Fresh = 8,
  Stopped = 16,
  Synthetic = 32
};

class Guard {
 public:
  explicit Guard(Profile p) noexcept;
  void Step(const Input& in) noexcept;
  bool Active() const noexcept {
    return p_.mode != Mode::Off && p_.mode != Mode::Shadow;
  }
  bool Blocked() const noexcept {
    return Active() &&
           (out_.state == State::Disarmed || out_.state >= State::Inhibited);
  }
  float Limit(float value) const noexcept;
  float Apply(float value) noexcept;
  void Record(float applied) noexcept;
  const Log& Result() const noexcept { return out_; }

 private:
  // Evaluate sensors exactly once per accepted frame. Step still executes
  // the age, link, neutral and latch checks at control-loop frequency.
  uint32_t Observe(const Input& in, uint32_t& inhibit) noexcept;
  uint32_t CheckStart(float applied, float rpm, float amps, uint32_t now,
                      bool valid) noexcept;
  const Profile p_;
  const bool valid_;
  Log out_{};
  struct Channel {
    uint32_t since{};
    bool pending{}, warning{};
    float cap{1};
  };
  std::array<Channel, 9> channels_{};
  uint64_t rx_{};
  uint32_t session_{}, last_{}, last_tick_{}, neutral_start_{},
      recovery_start_{}, stall_start_{}, reverse_start_{};
  uint32_t held_{};
  float cap_{1}, last_temp_{}, initial_rpm_{};
  bool seen_{}, armed_{}, latched_{}, neutral_{}, recovering_{}, stalling_{},
      reversing_{}, previous_hot_{}, demand_{};
  uint8_t good_{};
  Action previous_{};
  State peak_{};
};
}  // namespace rc_vehicle::protection
