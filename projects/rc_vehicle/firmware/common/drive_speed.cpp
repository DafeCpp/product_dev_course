#include "drive_speed.hpp"

#include <algorithm>
#include <cmath>

namespace rc_vehicle {
namespace {
constexpr uint32_t kTimeoutMs = 120;
constexpr uint32_t kMaxAgeMs = 40;
constexpr float kMaxStep = 0.18f;  // max contribution per rotor update, m/s
float Square(float x) noexcept { return x * x; }
}  // namespace

bool DriveSpeedProfile::Valid() const noexcept {
  const bool known = (vehicle_id == "himoto_sct16" && pole_pairs == 2) ||
                     (vehicle_id == "hsp_flying_fish_1" && pole_pairs == 1);
  return version == 1 && known && !revision.empty() && !calibration.empty() &&
         gear_ratio >= 1 && gear_ratio <= 100 && radius_m >= 0.005f &&
         radius_m <= 0.2f && (sign == 1 || sign == -1) &&
         (mode == SpeedMode::Shadow || (mode == SpeedMode::Fused && confirmed));
}

float DriveSpeedProfile::Speed(float erpm) const noexcept {
  if (!Valid() || !std::isfinite(erpm)) return 0;
  return sign * erpm / pole_pairs * (6.28318530718f / 60) / gear_ratio *
         radius_m;
}

void DriveSpeedFusion::Reset() noexcept {
  tracking_ = have_previous_ = slip_ = drift_ = false;
  stable_ = consistent_ = silence_ms_ = 0;
  imu_delta_ = last_good_ = 0;
  log_ = {};
}

bool DriveSpeedFusion::NewFrame(const EscTelemetry& f) noexcept {
  // A monotonic clock spans UART task restarts. Unsigned subtraction also
  // accepts UINT32_MAX -> 0 without admitting older sequence numbers.
  if (!f.rx_us || f.rx_us <= last_rx_) return false;
  if (last_rx_ && f.session != session_ && f.session - session_ >= 0x80000000u)
    return false;
  if (last_rx_ && session_ == f.session) {
    const uint32_t diff = f.sequence - sequence_;
    if (!diff || diff >= 0x80000000u) return false;
  } else {
    stable_ = consistent_ = 0;
    have_previous_ = false;
    session_ = f.session;
  }
  last_rx_ = f.rx_us;
  sequence_ = f.sequence;
  return true;
}

void DriveSpeedFusion::RecordFrame(const EscTelemetry& frame) noexcept {
  log_.sequence = frame.sequence;
  log_.rx_ms = static_cast<uint32_t>(frame.rx_us / 1000);
  log_.age_ms = frame.age_ms;
  log_.rtt_us = frame.rtt_us;
}

void DriveSpeedFusion::Pause(const DriveSpeedInput& in, bool imu_gap) noexcept {
  if (imu_gap && profile_ == in.profile) {
    // Don't switch back to a full-weight throttle anchor on one missing IMU
    // sample. The next comparison needs a new acceleration integration window.
    have_previous_ = false;
    imu_delta_ = 0;
    stable_ = consistent_ = 0;
    log_.source = SpeedSource::Predict;
  } else {
    Reset();
  }
  log_.mode = in.profile.mode;
  if (in.esc) {
    NewFrame(*in.esc);
    RecordFrame(*in.esc);
  }
  log_.reason = log_.tick = SpeedReason::Paused;
}

bool DriveSpeedFusion::Moving(const DriveSpeedInput& in) const noexcept {
  // Inhibit IMU-only ZUPT on coast. Never infer rest from locked wheels.
  return tracking_ && profile_ == in.profile &&
         profile_.mode == SpeedMode::Fused &&
         (silence_ms_ < kTimeoutMs || log_.source == SpeedSource::Backup) &&
         std::abs(last_good_) > 0.25f;
}

SpeedReason DriveSpeedFusion::Observe(const EscTelemetry& f, float accel,
                                      float steering, bool sliding,
                                      const VehicleEkf& ekf) noexcept {
  if (f.age_ms > kMaxAgeMs || f.rtt_us > (kMaxAgeMs - f.age_ms) * 1000)
    return SpeedReason::Stale;
  if (f.fault_code) return SpeedReason::Fault;
  if (!std::isfinite(f.erpm) || std::abs(f.erpm) > 100000 ||
      !std::isfinite(accel) || !std::isfinite(steering))
    return SpeedReason::Outlier;
  const float v = profile_.Speed(f.erpm);
  log_.drive = v;
  if (std::abs(v) > VehicleEkf::kMaxSpeedMs) return SpeedReason::Outlier;

  const float latency = f.age_ms * 0.001f + f.rtt_us * 1e-6f;
  // Conservative front/rear path disagreement, not a lateral observation.
  const float wheelbase = profile_.pole_pairs == 2 ? 0.20f : 0.26f;
  const float turn =
      0.15f * std::abs(v * steering) + wheelbase * std::abs(ekf.GetYawRate());
  const float quant = profile_.Speed(1);
  const float r = Square(0.08f) + Square(0.03f * v) + Square(accel * latency) +
                  Square(quant) / 12 + Square(turn);
  const float error = v - log_.predicted;
  log_.innovation = error;
  log_.variance = r;
  log_.nis = Square(error) / (ekf.GetVxVariance() + r);

  if (sliding) drift_ = true;
  const float delta = v - previous_drive_ - imu_delta_;
  const bool jump =
      have_previous_ && std::abs(delta) > 0.25f + latency * std::abs(accel);
  previous_drive_ = v;
  have_previous_ = true;
  if (sliding || jump ||
      (std::abs(v) < 0.1f && std::abs(log_.predicted) > 0.5f)) {
    slip_ = true;
    consistent_ = 0;
    return SpeedReason::Slip;
  }
  // Hysteresis: a persistent high wheel speed following spin-up is not
  // independent evidence of body motion, even as prediction P grows.
  if (slip_ && std::abs(error) > 0.35f && !drift_) return SpeedReason::Slip;
  const float min_erpm = profile_.pole_pairs == 2 ? 750.f : 90.f;
  if (std::abs(f.erpm) < min_erpm) {
    if (std::abs(log_.predicted) < 0.35f) last_good_ = 0;
    consistent_ = 0;
    return SpeedReason::LowRpm;
  }
  // Permit slow reacquisition after IMU drift only with coherent motion.
  const bool coherent = std::abs(log_.predicted) > 0.25f &&
                        v * log_.predicted > 0 && std::abs(error) < 2.5f;
  consistent_ = coherent ? std::min(consistent_ + 1, 25u) : 0;
  if (slip_ && std::abs(error) > 0.35f && consistent_ < 25)
    return SpeedReason::Slip;
  slip_ = drift_ = false;
  if (log_.nis > 9 || std::abs(error) > 1.0f ||
      (std::abs(log_.predicted) < 0.1f && std::abs(v) > 0.35f)) {
    if (consistent_ < 25) return SpeedReason::Outlier;
    log_.variance = std::max(r, Square(error) / 4);
  }
  stable_ = std::min(stable_ + 1, 8u);
  if (stable_ < 3) return SpeedReason::Acquiring;
  log_.variance *= Square(6.f / (stable_ - 2));
  // Bound K*innovation by increasing R, not by clipping the EKF state.
  log_.variance = std::max(
      log_.variance, ekf.GetVxVariance() * (std::abs(error) / kMaxStep - 1));
  last_good_ = v;
  return SpeedReason::Accepted;
}

void DriveSpeedFusion::Update(VehicleEkf& ekf, const DriveSpeedInput& in,
                              float motor, float motor_r, bool motor_active,
                              float accel, float steering, bool sliding,
                              uint32_t dt_ms) noexcept {
  if (!(profile_ == in.profile)) {
    Reset();
    profile_ = in.profile;
  }
  const bool requested = profile_.enabled && profile_.mode != SpeedMode::Off;
  const bool active = requested && profile_.Valid();
  const bool fused = active && profile_.mode == SpeedMode::Fused;
  log_.mode = profile_.mode;
  const uint64_t prior = last_rx_;
  const bool fresh = in.esc && NewFrame(*in.esc);
  silence_ms_ += std::min(dt_ms, kTimeoutMs);
  silence_ms_ = std::min(silence_ms_, kTimeoutMs);
  if (std::isfinite(accel)) imu_delta_ += accel * (dt_ms * 0.001f);
  if (silence_ms_ >= kTimeoutMs) {
    stable_ = consistent_ = 0;
    have_previous_ = false;
    imu_delta_ = 0;
  }
  bool use_rotor = false;
  if (fresh) RecordFrame(*in.esc);
  if (!active) {
    log_.tick = log_.reason =
        requested ? SpeedReason::Profile : SpeedReason::Off;
  } else if (!in.esc) {
    log_.tick = SpeedReason::Missing;
  } else if (!fresh) {
    log_.tick = (in.esc->sequence == sequence_ && in.esc->rx_us == prior)
                    ? SpeedReason::Duplicate
                    : SpeedReason::Order;
    if (in.esc->age_ms > kMaxAgeMs) log_.tick = SpeedReason::Stale;
  } else {
    const auto& f = *in.esc;
    ++log_.received;
    log_.predicted = ekf.GetVx();
    log_.vy = ekf.GetVy();
    log_.motor = motor;
    log_.drive = log_.variance = log_.innovation = log_.nis = 0;
    log_.tick = log_.reason = Observe(f, accel, steering, sliding, ekf);
    imu_delta_ = 0;
    if (log_.tick != SpeedReason::Fault && log_.tick != SpeedReason::Stale &&
        !(log_.tick == SpeedReason::Outlier && log_.variance == 0)) {
      silence_ms_ = 0;
      tracking_ = true;
    }
    if (log_.tick == SpeedReason::Accepted) {
      ++log_.accepted;
      use_rotor = fused;
    } else {
      ++log_.rejected;
      if (log_.tick != SpeedReason::Acquiring) stable_ = 0;
      if (log_.tick == SpeedReason::Fault || log_.tick == SpeedReason::Stale ||
          (log_.tick == SpeedReason::Outlier && log_.variance == 0)) {
        consistent_ = 0;
        have_previous_ = false;
      }
    }
  }
  log_.source = SpeedSource::Predict;
  if (use_rotor) {
    log_.source = SpeedSource::Rotor;
    ekf.UpdateSpeed(log_.drive, log_.variance);
  } else if (motor_active && (!fused || !tracking_)) {
    log_.source = SpeedSource::Motor;
    ekf.UpdateSpeed(motor, motor_r);
  } else if (motor_active && silence_ms_ >= kTimeoutMs && !sliding) {
    log_.source = SpeedSource::Backup;
    const float r =
        std::max(4 * motor_r, ekf.GetVxVariance() *
                                  (std::abs(motor - ekf.GetVx()) / 0.04f - 1));
    ekf.UpdateSpeed(motor, r);
  }
  // After a link loss, let the bounded backup slow the estimate first.
  // Avoid a discontinuous ZUPT on the first timeout tick while coasting.
  if (log_.source == SpeedSource::Backup) last_good_ = ekf.GetVx();
  if (fresh || !active) log_.corrected = ekf.GetVx();
}
}  // namespace rc_vehicle
