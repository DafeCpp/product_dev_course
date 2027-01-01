#include "energy_meter.hpp"

#include <algorithm>
#include <cmath>

namespace rc_vehicle {
namespace {
constexpr uint64_t kMaxWindowUs = 40000, kStaleUs = 200000;
constexpr double kUsPerHour = 3600000000.;
bool Fraction(float z) { return z >= 0 && z <= 1; }
}  // namespace
bool PackProfile::Valid() const noexcept {
  if ((origin != Origin::Label && origin != Origin::Measured &&
       origin != Origin::Synthetic) ||
      !id || !revision || cells < 1 || cells > 12 ||
      !(nominal_ah > 0 && nominal_ah <= 100 && usable_ah > 0 &&
        usable_ah <= nominal_ah * 1.2f && eta > 0 && Fraction(eta) &&
        Fraction(eta_uncertainty) && ohm >= 0 && ohm <= 2 && aux_a >= 0 &&
        aux_a <= 20 && rest_a > 0 && rest_a <= 2 && rest_s >= 1 &&
        rest_s <= 3600 && stable_v > 0 && stable_v <= .2f) ||
      count < 2 || count > curve.size() || curve[0].soc != 0 ||
      curve[count - 1].soc != 1 || source.empty() || date.empty() ||
      conditions.empty() ||
      (calibrated && (origin != Origin::Measured || !aux_known)) ||
      (chemistry != Chemistry::LiPo && chemistry != Chemistry::LiHV))
    return false;
  for (unsigned i = 0; i < count; i++) {
    auto p = curve[i];
    if (!Fraction(p.soc) ||
        !(p.volts >= 2.5f * cells &&
          p.volts <= (chemistry == Chemistry::LiPo ? 4.21f : 4.36f) * cells) ||
        (i && (p.soc <= curve[i - 1].soc || p.volts < curve[i - 1].volts)))
      return false;
  }
  return true;
}
float PackProfile::Voltage(float z) const noexcept {
  for (unsigned i = 1; i < count; i++) {
    auto a = curve[i - 1], b = curve[i];
    if (z <= b.soc)
      return std::lerp(a.volts, b.volts, (z - a.soc) / (b.soc - a.soc));
  }
  return curve[count - 1].volts;
}
std::optional<float> PackProfile::FromRest(float v) const noexcept {
  for (unsigned i = 1; i < count; i++) {
    auto a = curve[i - 1], b = curve[i];
    if (b.volts - a.volts <= 2 * stable_v && v >= a.volts - stable_v &&
        v <= b.volts + stable_v)
      return {};
  }
  for (unsigned i = 1; i < count; i++) {
    auto a = curve[i - 1], b = curve[i];
    if (v >= a.volts && v <= b.volts)
      return std::lerp(a.soc, b.soc, (v - a.volts) / (b.volts - a.volts));
  }
  return {};
}
float PackProfile::ReserveWh(float z) const noexcept {
  float sum = 0;
  for (unsigned i = 1; i < count && curve[i - 1].soc < z; i++) {
    auto a = curve[i - 1];
    float end = std::min(z, curve[i].soc);
    sum += (end - a.soc) * (a.volts + Voltage(end)) * .5f;
  }
  return sum * usable_ah;
}
bool EnergyMeter::Start(uint64_t now, const PackProfile* p,
                        std::optional<float> initial) noexcept {
  if ((p && !p->Valid()) || (initial && (!p || !Fraction(*initial))))
    return false;
  pack_ = p;
  known_ = initial.has_value();
  source_ = known_ ? SocSource::Confirmed : SocSource::Unknown;
  soc_ = initial.value_or(0);
  outside_ = incomplete_ = false;
  running_ = true;
  last_ = {};
  ResetTrip(now);
  out_.log.reason = static_cast<uint8_t>(trip_ > 1 ? EnergyReason::Swap
                                                   : EnergyReason::Start);
  return true;
}
void EnergyMeter::Break(EnergyReason reason) noexcept {
  continuous_ = false;
  rest_start_ = steady_start_ = 0;
  rest_done_ = false;
  out_.log.reason = static_cast<uint8_t>(reason);
}
void EnergyMeter::End(uint64_t now) noexcept {
  if (!running_) return;
  running_ = false;
  Break(EnergyReason::End);
  Publish(now);
}
void EnergyMeter::ResetTrip(uint64_t now) noexcept {
  if (!running_) return;
  // Keep the frame watermark and SOC; do not carry the preceding window.
  start_ = now;
  covered_ = 0;
  out_ = {};
  out_.active = true;
  std::fill_n(flow_, 4, 0.);
  delta_ = {};
  out_.log.trip = ++trip_;
  if (pack_) {
    out_.log.pack = pack_->id;
    out_.log.revision = pack_->revision;
    out_.log.origin = static_cast<uint8_t>(pack_->origin);
    out_.log.calibrated = pack_->calibrated;
  }
  Break(EnergyReason::Reset);
  Publish(now);
}
void EnergyMeter::Rest(const EscTelemetry& f, float current) noexcept {
  if (!pack_->calibrated || !pack_->aux_known) return;
  float v = f.input_voltage_v;
  if (std::abs(current) > pack_->rest_a * 1.25f) {
    rest_start_ = 0;
    rest_done_ = false;
    return;
  }
  if (rest_done_ || (!rest_start_ && std::abs(current) > pack_->rest_a)) return;
  rest_min_ = std::min(rest_min_, v);
  rest_max_ = std::max(rest_max_, v);
  if (!rest_start_ || rest_max_ - rest_min_ > pack_->stable_v) {
    rest_start_ = f.rx_us;
    rest_min_ = rest_max_ = v;
    return;
  }
  if (f.rx_us - rest_start_ < pack_->rest_s * 1e6f) return;
  if (auto z = pack_->FromRest(v + current * pack_->ohm)) {
    soc_ = known_ ? soc_ + .1 * (*z - soc_) : *z;
    if (!known_) {
      incomplete_ = false;
      source_ = SocSource::Rest;
    }
    known_ = rest_done_ = true;
  }
}
void EnergyMeter::Update(uint64_t now, const EscTelemetry* frame) noexcept {
  if (!running_ || now < start_) return;
  if (!frame && continuous_) {
    Break(now >= last_.rx_us + kStaleUs ? EnergyReason::Timeout
                                        : EnergyReason::Gap);
    incomplete_ = true;
  }
  if (!frame || !frame->rx_us || frame->rx_us < start_ || frame->rx_us > now ||
      frame->rx_us <= last_.rx_us) {
    Publish(now);
    return;
  }
  const auto& f = *frame;
  bool same = f.session == last_.session;
  uint32_t step = f.sequence - last_.sequence;
  if (last_.rx_us && ((same && (!step || step >= 0x80000000u)) ||
                      (!same && f.session - last_.session >= 0x80000000u))) {
    Publish(now);
    return;
  }
  auto& l = out_.log;
  l.session = f.session;
  l.rx_lo = f.rx_us;
  l.rx_hi = f.rx_us >> 32;
  l.tacho = f.tachometer;
  l.tacho_abs = f.tachometer_abs;
  l.ticks = f.counters;
  l.id_a = f.avg_id;
  l.iq_a = f.avg_iq;
  l.motor_c = f.temp_motor_c;
  l.flags = (f.fet_valid ? Fet : 0) | (f.motor_sensor ? MotorSensor : 0) |
            ((f.motor_sensor && f.motor_temp_valid) ? MotorTemp : 0);
  l.watts = l.sag_v = 0;
  auto dt = f.rx_us - last_.rx_us;
  if (!f.electrical_valid ||
      !(f.input_voltage_v >= 1 && f.input_voltage_v <= 60 &&
        std::abs(f.input_current_a) <= 200) ||
      now - f.rx_us > kStaleUs) {
    Break(EnergyReason::Invalid);
    incomplete_ = true;
    last_ = f;
    Publish(now);
    return;
  }
  if (continuous_) {
    if (!same)
      Break(EnergyReason::Restart);
    else if (step != 1 || dt > kMaxWindowUs)
      Break(EnergyReason::Gap);
    else
      for (unsigned i = 0; i < 4; i++) {
        // Negative jumps (including signed overflow) start a new baseline.
        int64_t d = int64_t(f.counters[i]) - last_.counters[i];
        if (d < 0 ||
            d > 2 + (i < 2 ? 200. : 12000.) * 10000 * dt / kUsPerHour) {
          Break(EnergyReason::Counter);
          break;
        }
      }
  }
  const float a = f.input_current_a, v = f.input_voltage_v, w = a * v;
  l.flags |= Electrical;
  l.watts = w;
  float pack_a = a + (pack_ && pack_->aux_known ? pack_->aux_a : 0);
  if (!continuous_) {
    ++l.segment;
    if (l.segment > 1 || f.rx_us - start_ > kMaxWindowUs) incomplete_ = true;
  } else {
    // I_in is the mean over the preceding poll window. U is sampled at its end.
    const double hours = dt / kUsPerHour;
    flow_[a < 0] += std::abs(a) * hours;
    flow_[2 + (w < 0)] += std::abs(w) * hours;
    covered_ += dt;
    for (unsigned i = 0; i < 4; i++)
      delta_[i] += int64_t(f.counters[i]) - last_.counters[i];
    if (known_)
      soc_ -=
          pack_a * hours * (pack_a < 0 ? pack_->eta : 1.) / pack_->usable_ah;
    l.reason = static_cast<uint8_t>(EnergyReason::Ok);
  }
  continuous_ = true;
  last_ = f;
  if (pack_) {
    outside_ |= known_ && (soc_ < 0 || soc_ > 1);
    Rest(f, pack_a);
    if (known_) l.sag_v = pack_->Voltage(std::clamp(soc_, 0., 1.)) - v;
  }
  const float pack_w = pack_a * v;
  if (pack_w < 1 || !steady_start_ ||
      std::abs(pack_w - steady_w_) > .1f * steady_w_) {
    steady_start_ = pack_w >= 1 ? f.rx_us : 0;
    steady_w_ = pack_w;
    steady_w_us_ = 0;
  } else {
    steady_w_us_ += pack_w * double(dt);
  }
  if (!out_.min_v || v < out_.min_v) {
    out_.min_v = v;
    out_.min_ms = f.rx_us / 1000;
  }
  out_.peak_w = std::max(out_.peak_w, w);
  out_.return_w = std::max(out_.return_w, -w);
  Publish(now);
}
void EnergyMeter::Publish(uint64_t now) noexcept {
  auto& l = out_.log;
  auto age = now >= last_.rx_us ? now - last_.rx_us : 0;
  out_.age_ms = last_.rx_us ? age / 1000 : 0;
  if (running_ && age > kStaleUs && continuous_) {
    Break(EnergyReason::Timeout);
    incomplete_ = true;
  }
  if (!continuous_) l.flags &= ~Electrical;
  l.covered_s = covered_ * 1e-6;
  const uint64_t end = continuous_ ? last_.rx_us : now;
  l.missing_s = (std::max(end, start_ + covered_) - start_ - covered_) * 1e-6;
  l.soc_source = static_cast<uint8_t>(source_);
  l.out_ah = flow_[0];
  l.in_ah = flow_[1];
  l.out_wh = flow_[2];
  l.in_wh = flow_[3];
  for (unsigned i = 0; i < 4; i++) l.esc_delta[i] = delta_[i] * .0001;
  out_.mean_w = covered_ ? (flow_[2] - flow_[3]) * kUsPerHour / covered_ : 0;
  auto quality = EnergyQuality::Trip;
  out_.minutes = 0;
  if (pack_ && pack_->aux_known) l.flags |= AuxKnown;
  if (incomplete_) l.flags |= Incomplete;
  if (known_) {
    l.flags |= SocKnown;
    if (outside_) l.flags |= Outside;
    l.soc = std::clamp(soc_, 0., 1.);
    l.remaining_ah = l.soc * pack_->usable_ah;
    l.reserve_wh = pack_->ReserveWh(l.soc);
    quality = pack_->calibrated && !outside_ && !incomplete_
                  ? EnergyQuality::Calibrated
                  : EnergyQuality::Estimate;
    if (steady_start_ && last_.rx_us - steady_start_ >= 30000000 &&
        pack_->aux_known && !outside_ && !incomplete_ &&
        l.covered_s >= 19 * l.missing_s)
      out_.minutes =
          60 * l.reserve_wh * (last_.rx_us - steady_start_) / steady_w_us_;
  }
  if (!continuous_)
    quality = l.segment ? EnergyQuality::Stale : EnergyQuality::None;
  l.quality = static_cast<uint8_t>(quality);
}
}  // namespace rc_vehicle
