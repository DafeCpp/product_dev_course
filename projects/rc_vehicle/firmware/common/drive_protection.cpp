#include "drive_protection.hpp"

#include <algorithm>
#include <cmath>

namespace rc_vehicle::protection {
namespace {
constexpr uint32_t kMaxDelay = 60000;
constexpr uint32_t kBenchRevision = 59901;
// Preserve the independent LOS-597 bench cutoffs. The classification is
// suspicious startup, never proof of wheel direction from the PLL.
constexpr float kOppositeErpm = 250;
constexpr float kImmediateErpm = 400;
constexpr uint32_t kOppositeMs = 50;
// Compare raw VESC eRPM in the same frame as the pre-PWM throttle.
float DriveErpm(const MotorConfig& motor, float raw) noexcept {
  return motor.reversed ? -raw : raw;
}
bool Positive(float v) noexcept { return std::isfinite(v) && v > 0; }
}  // namespace
Profile Bench(MotorConfig motor) noexcept {
  return {.mode = Mode::Shadow,
          .map = Map::Unknown,
          .motor = motor,
          .revision = kBenchRevision,
          .bands = {{{55, 60, 65, 80, 0},
                     {60, 65, 70, 85, 0},
                     {11.4f, 11.1f, 10.8f, 10.2f, 60},
                     {12.15f, 12.3f, 12.45f, 12.65f, 0},
                     {3, 4, 5, 8, 100},
                     {6, 8, 10, 16, 80},
                     {35, 45, 55, 90, 120},
                     {18000, 20000, 22000, 26000, 0},
                     {9000, 10000, 11000, 13000, 0}}},
          .charge_a = 0,
          .stall_a = 6,
          .stall_erpm = 300,
          .trend_c_s = 8,
          .suspect_ms = 40,
          .degraded_ms = 80,
          .timeout_ms = 160,
          .neutral_ms = 200,
          .recovery_ms = 300,
          .stall_ms = 300,
          .reverse_ms = kOppositeMs};
}
bool Profile::Valid() const noexcept {
  if (mode != Mode::Shadow && mode != Mode::Active) return false;
  if (!motor.IsValid() || motor.profile != MotorProfile::VescPwm || !revision ||
      !std::isfinite(charge_a) || charge_a < 0 || !Positive(stall_a) ||
      !Positive(stall_erpm) || !Positive(trend_c_s))
    return false;
  if (mode == Mode::Active &&
      (!verified || !chassis || !drive || !pack || !battery ||
       (map != Map::Bidirectional && map != Map::BrakeOnly)))
    return false;
  if (!(suspect_ms && suspect_ms < degraded_ms && degraded_ms < timeout_ms &&
        timeout_ms <= 200))
    return false;
  for (auto ms : {neutral_ms, recovery_ms, stall_ms, reverse_ms})
    if (ms < 40 || ms > kMaxDelay) return false;
  for (size_t i = 0; i < bands.size(); ++i) {
    auto b = bands[i];
    for (float v : {b.clear, b.warn, b.start, b.stop})
      if (!Positive(v)) return false;
    if (i == 2) {
      if (!(b.clear > b.warn && b.warn > b.start && b.start > b.stop))
        return false;
    } else if (!(b.clear < b.warn && b.warn < b.start && b.start < b.stop))
      return false;
    if (b.delay_ms > kMaxDelay) return false;
  }
  return reverse_ms <= kOppositeMs && bands[2].clear < bands[3].clear;
}

Guard::Guard(Profile p) noexcept
    : p_(p), valid_(p.Valid()), latched_(p.restore_latch) {
  out_.mode = p.mode;
  out_.revision = p.revision;
  if (latched_) out_.first = Storage;
}

uint32_t Guard::CheckStart(float applied, float rpm, float amps, uint32_t now,
                           bool valid) noexcept {
  uint32_t trip = 0;
  const bool accelerating =
      std::abs(applied) > .1f && (applied > 0 || p_.map == Map::Bidirectional);
  if (!accelerating || !valid || amps < p_.stall_a ||
      std::abs(rpm) >= p_.stall_erpm)
    stalling_ = false;
  else if (!stalling_) {
    stalling_ = true;
    stall_start_ = now;
    initial_rpm_ = std::abs(rpm);
  } else if (std::abs(rpm) > initial_rpm_ + 50) {
    initial_rpm_ = std::abs(rpm);
    stall_start_ = now;
  } else if (now - stall_start_ >= p_.stall_ms)
    trip |= Stall;
  if (!accelerating || !valid || std::abs(rpm) < kOppositeErpm ||
      applied * rpm >= 0 || !demand_)
    reversing_ = false;
  else if (std::abs(rpm) >= kImmediateErpm)
    trip |= WrongWay;
  else if (!reversing_) {
    reversing_ = true;
    reverse_start_ = now;
  } else if (now - reverse_start_ >= p_.reverse_ms)
    trip |= WrongWay;
  if (!valid)
    demand_ = false;
  else if (std::abs(rpm) < p_.stall_erpm)
    demand_ = true;
  else if (applied * rpm > 0 || !accelerating)
    demand_ = false;
  out_.suspect_ms = stalling_    ? now - stall_start_
                    : reversing_ ? now - reverse_start_
                                 : 0;
  return trip;
}

uint32_t Guard::Observe(const Input& in, uint32_t& inhibit) noexcept {
  const auto now = in.now;
  const auto* f = in.esc;
  auto& o = out_;
  uint32_t trip = 0;
  // A duplicate, reordered reply or a failed poll cannot renew the watchdog.
  const bool restart = f && seen_ && f->session != session_;
  const uint32_t advance = f ? f->sequence - o.sequence : 0;
  const bool fresh =
      f && (!seen_ || (f->rx_us > rx_ &&
                       (restart || (advance && advance < 0x80000000u))));
  if (!fresh) return 0;
  const bool gap = seen_ && (now - last_ >= p_.suspect_ms || advance > 1);
  if (seen_ && now - last_ >= p_.timeout_ms) inhibit |= Lost;
  if (gap || restart) {
    good_ = 0;
    demand_ = false;
    stalling_ = reversing_ = false;
    previous_hot_ = false;
  }
  if (restart ||
      in.energy.reason == static_cast<uint8_t>(EnergyReason::Restart))
    inhibit |= Restart;
  held_ = gap ? static_cast<uint32_t>(Missed) : 0;
  const float seconds = seen_ ? static_cast<float>(f->rx_us - rx_) * 1e-6f : 0;
  seen_ = true;
  session_ = f->session;
  rx_ = f->rx_us;
  last_ = now - f->age_ms;
  o.sequence = f->sequence;
  o.flags |= Fresh;
  if (f->fault_code) {
    trip |= EscFault;
    if (!o.fault) o.fault = f->fault_code;
  }
  const bool temp_ok = f->fet_valid && std::isfinite(f->temp_fet_c);
  const bool motor_ok =
      f->motor_sensor && f->motor_temp_valid && std::isfinite(f->temp_motor_c);
  const bool rpm_ok = std::isfinite(f->erpm) && std::abs(f->erpm) <= 500000;
  const bool current_ok =
      std::isfinite(f->motor_current_a) && std::abs(f->motor_current_a) <= 200;
  if (!temp_ok || !rpm_ok || !current_ok || (p_.require_motor && !motor_ok) ||
      !f->electrical_valid || !Positive(f->input_voltage_v) ||
      !std::isfinite(f->input_current_a))
    held_ |= Invalid;
  if (temp_ok && previous_hot_ && seconds > 0 &&
      f->temp_fet_c >= p_.bands[0].clear &&
      f->temp_fet_c - last_temp_ >= seconds * p_.trend_c_s)
    held_ |= Rising;
  previous_hot_ = temp_ok;
  last_temp_ = f->temp_fet_c;
  if (f->electrical_valid && -f->input_current_a > p_.charge_a) trip |= Charge;
  const float rpm = DriveErpm(p_.motor, f->erpm);
  const float amps = std::abs(f->motor_current_a);
  const std::array<float, 9> values{f->temp_fet_c,
                                    f->temp_motor_c,
                                    f->input_voltage_v,
                                    f->input_voltage_v,
                                    f->input_current_a,
                                    amps,
                                    f->input_voltage_v * f->input_current_a,
                                    rpm,
                                    -rpm};
  o.channel = 0;
  o.measured = o.threshold = 0;
  float lowest = 2;
  for (size_t i = 0; valid_ && i < values.size(); ++i) {
    if ((i == 0 && !temp_ok) || (i == 1 && (!p_.require_motor || !motor_ok)) ||
        ((i == 7 || i == 8) && !rpm_ok) || (i == 5 && !current_ok) ||
        ((i == 2 || i == 3 || i == 4 || i == 6) && !f->electrical_valid) ||
        !std::isfinite(values[i]))
      continue;
    auto& c = channels_[i];
    const auto b = p_.bands[i];
    const float x = values[i];
    const uint32_t bit = 1u << i;
    const auto reached = [&](float v) { return bit == LowV ? x <= v : x >= v; };
    if (!reached(b.clear) || x == b.clear) c = {};
    if (reached(b.warn)) c.warning = true;
    if (!reached(b.start))
      c.pending = false;
    else if (!c.pending || gap || restart) {
      c.pending = true;
      c.since = now;
    }
    if (reached(b.stop)) trip |= bit;
    if (c.pending && (now - c.since >= b.delay_ms || reached(b.stop)))
      c.cap = std::min(c.cap,
                       std::clamp((b.stop - x) / (b.stop - b.start), 0.f, 1.f));
    if (c.warning) {
      held_ |= bit;
      if (c.cap < lowest) {
        lowest = c.cap;
        o.channel = bit;
        o.measured = x;
        o.threshold = reached(b.stop) ? b.stop : c.pending ? b.start : b.warn;
      }
    }
  }
  trip |= CheckStart(in.applied, rpm, amps, now, rpm_ok && current_ok);
  held_ |= trip;
  if (held_ || trip || inhibit || f->age_ms >= p_.suspect_ms)
    good_ = 0;
  else if (good_ < 3)
    ++good_;

  return trip;
}

void Guard::Step(const Input& in) noexcept {
  if (p_.mode == Mode::Off) return;
  auto& o = out_;
  const auto now = in.now;
  const uint32_t dt = now - last_tick_;
  last_tick_ = now;
  o.intent = std::isfinite(in.intent) ? in.intent : 0;
  o.before = o.after = 0;
  o.flags = (p_.verified && p_.revision != kBenchRevision ? 0 : Synthetic) |
            (p_.require_motor ? Thermistor : 0) |
            (in.op.stationary ? Stopped : 0);
  const bool reset = in.op.action == Action::Reset && previous_ == Action::None;
  const bool arm = in.op.action == Action::Arm && previous_ == Action::None;
  previous_ = in.op.action;
  uint32_t inhibit = 0, trip = 0, warn = 0;
  if (!valid_) inhibit |= Configuration;
  if (Active() && !p_.journal_ready) inhibit |= Storage;
#ifdef ESP_PLATFORM
  // The host exercises the active path with synthetic thresholds. A copied
  // fixture must never grant drive permission on a physical controller.
  if (Active() && p_.revision == kBenchRevision) inhibit |= Configuration;
#endif
  if (in.failsafe || !in.source) inhibit |= Link;
  if (!std::isfinite(in.intent) || !std::isfinite(in.requested) ||
      !std::isfinite(in.applied))
    inhibit |= Invalid;
  const auto& e = in.energy;
  if (Active() && (e.pack != p_.pack || e.revision != p_.battery ||
                   e.reason == static_cast<uint8_t>(EnergyReason::Swap) ||
                   e.reason == static_cast<uint8_t>(EnergyReason::End)))
    inhibit |= PackChanged;
  if ((e.flags & SocKnown) &&
      e.quality == static_cast<uint8_t>(EnergyQuality::Calibrated) &&
      e.soc < .15f)
    warn |= LowSoc;
  const auto* f = in.esc;
  trip = Observe(in, inhibit);
  o.age = seen_ ? now - last_ : UINT32_MAX;
  // Never let a held snapshot under-report its age due to scheduler jitter.
  if (f && seen_ && f->rx_us == rx_) o.age = std::max(o.age, f->age_ms);
  // A missing reply before the first timeout is not a new sample. A gap
  // reported by the UART task can precede the local age threshold.
  if (seen_ && e.reason == static_cast<uint8_t>(EnergyReason::Gap))
    warn |= Missed;
  if (!seen_)
    inhibit |= Waiting;
  else if (o.age >= p_.timeout_ms)
    inhibit |= Lost;
  else if (o.age >= p_.suspect_ms)
    warn |= Stale;
  inhibit |= held_ & Invalid;
  warn |= held_ & ~Invalid;
  if (reversing_ && o.age < p_.suspect_ms && std::abs(in.applied) > .1f && f &&
      f->rx_us == rx_ && DriveErpm(p_.motor, f->erpm) * in.applied < 0 &&
      now - reverse_start_ >= p_.reverse_ms)
    trip |= WrongWay;
  if (inhibit || trip || warn) good_ = 0;
  if (inhibit || std::abs(in.applied) <= .1f) {
    stalling_ = reversing_ = false;
  }
  const bool neutral = std::abs(in.intent) <= .02f &&
                       std::abs(in.requested) <= .02f && in.source;
  if (!neutral || good_ < 3)
    neutral_ = false;
  else if (!neutral_) {
    neutral_ = true;
    neutral_start_ = now;
  }
  o.neutral_ms = neutral_ ? now - neutral_start_ : 0;
  const bool ready = neutral_ && o.neutral_ms >= p_.neutral_ms && f &&
                     f->rx_us == rx_ && f->sequence == o.sequence;
  if (ready) o.flags |= Ready;
  o.reasons = warn | inhibit | trip;
  if (trip || inhibit) {
    if (trip) latched_ = true;
    if ((trip || armed_) && !o.first) {
      o.first = trip ? trip : inhibit;
      o.first_ms = now;
    }
    armed_ = false;
  }
  if (latched_ && ready && reset && in.op.stationary && f &&
      std::abs(f->erpm) < 50) {
    latched_ = false;
    neutral_ = false;
    good_ = 0;
    o.flags &= ~Ready;
    o.neutral_ms = 0;
  } else if (!latched_ && ready && (arm || p_.mode == Mode::Shadow)) {
    armed_ = true;
  }
  float target = 1;
  for (const auto& c : channels_) target = std::min(target, c.cap);
  if (warn & (Stale | Missed)) target = std::min(target, std::abs(in.applied));
  if (seen_ && o.age >= p_.degraded_ms) target = std::min(target, .2f);
  if (target < cap_) cap_ = target;
  if (!neutral || warn || inhibit || trip)
    recovering_ = false;
  else if (!recovering_) {
    recovery_start_ = now;
    recovering_ = true;
  } else if (now - recovery_start_ >= p_.recovery_ms)
    cap_ = std::min(target, cap_ + .001f * std::min<uint32_t>(dt, 20));
  const State before = o.state;
  o.state = latched_   ? State::Latched
            : inhibit  ? State::Inhibited
            : !armed_  ? State::Disarmed
            : cap_ < 1 ? State::Derated
            : warn     ? State::Warning
                       : State::Normal;
  if (o.state != before) ++o.trips;
  if (o.state > peak_ && o.reasons && (!(o.reasons & Waiting) || trip)) {
    peak_ = o.state;
    o.worst = o.reasons;
  }
  const bool allowed = armed_ && !latched_;
  o.forward = allowed ? cap_ : 0;
  const bool brake = allowed && p_.map == Map::BrakeOnly && p_.charge_a > 0 &&
                     !(warn & (HighV | Stale | Missed));
  if (brake) o.flags |= BrakeAllowed;
  o.reverse = brake                                     ? 1.f
              : allowed && p_.map == Map::Bidirectional ? cap_
                                                        : 0.f;
}
float Guard::Limit(float value) const noexcept {
  if (!std::isfinite(value)) return 0;
  return std::clamp(value, -out_.reverse, out_.forward);
}
float Guard::Apply(float value) noexcept {
  if (p_.mode == Mode::Off) return value;
  out_.before = std::isfinite(value) ? value : 0;
  return Active() ? Limit(value) : value;
}
void Guard::Record(float value) noexcept {
  if (p_.mode == Mode::Off) return;
  out_.after = std::isfinite(value) ? value : 0;
  out_.pulse = ThrottlePulseUs(p_.motor, value);
}
}  // namespace rc_vehicle::protection
