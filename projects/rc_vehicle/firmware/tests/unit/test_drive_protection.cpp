#include <gtest/gtest.h>

#include <cmath>
#include <limits>

#include "drive_protection.hpp"

namespace rc_vehicle::protection {
namespace {
Profile Fixture() {
  auto p = Bench(MotorConfig::Defaults(MotorProfile::VescPwm));
  p.mode = Mode::Active;
  p.verified = p.journal_ready = true;
  p.map = Map::Bidirectional;
  p.pack = p.battery = p.drive = p.chassis = 1;
  return p;
}
struct Stand {
  Guard g;
  EscTelemetry f{.input_voltage_v = 12,
                 .temp_fet_c = 35,
                 .electrical_valid = true,
                 .fet_valid = true};
  EnergyLog e{.pack = 1, .revision = 1};
  uint32_t t{};
  explicit Stand(Profile p = Fixture()) : g(p) {}
  void tick(float throttle = 0, Operator op = {}, uint32_t dt = 20,
            bool update = true, bool link = true) {
    t += dt;
    if (update) {
      ++f.sequence;
      f.rx_us += dt * 1000;
    }
    g.Step({t, &f, e, throttle, throttle, g.Limit(throttle), link, !link, op});
  }
  void run(int n, float throttle = 0) {
    while (n--) tick(throttle);
  }
  void arm() {
    run(14);
    tick(0, {Action::Arm});
    ASSERT_EQ(g.Result().state, State::Normal);
  }
};
TEST(Protection, PolicyAndRestart) {
  for (int i = 0; i < 9; ++i) {
    auto p = Fixture();
    p.bands[i].stop = p.bands[i].start;
    EXPECT_FALSE(p.Valid());
    p = Fixture();
    p.bands[i].clear = NAN;
    EXPECT_FALSE(p.Valid());
  }
  for (int i = 0; i < 6; ++i) {
    auto p = Fixture();
    switch (i) {
      case 0:
        p.verified = false;
        break;
      case 1:
        p.charge_a = -1;
        break;
      case 2:
        p.map = Map::Unknown;
        break;
      case 3:
        p.timeout_ms = p.degraded_ms;
        break;
      case 4:
        p.journal_ready = false;
        break;
      case 5:
        p.restore_latch = true;
        break;
    }
    Stand s(p);
    s.run(20);
    s.tick(0, {Action::Arm});
    EXPECT_TRUE(s.g.Blocked());
    EXPECT_EQ(s.g.Apply(.8f), 0);
  }
  Stand s;
  s.arm();
  s.tick();
  ++s.f.session;
  s.tick(.9f);
  EXPECT_TRUE(s.g.Result().reasons & Restart);
  s.run(30, .9f);
  EXPECT_TRUE(s.g.Blocked());
  s.arm();
  ++s.e.revision;
  s.tick(.4f);
  EXPECT_TRUE(s.g.Result().reasons & PackChanged);
}
TEST(Protection, FramesAndWrap) {
  Stand s;
  s.t = UINT32_MAX - 100;
  s.f.sequence = UINT32_MAX - 1;
  s.tick();
  for (int i = 0; i < 100; i++) s.tick(0, {Action::Arm}, 2, false);
  EXPECT_FALSE(s.g.Result().flags & Ready);
  EXPECT_TRUE(s.g.Result().reasons & Lost);
  s.tick();
  s.run(75);
  s.arm();
  s.tick(.5f, {}, 40, false);
  EXPECT_TRUE(s.g.Result().reasons & Stale);
  EXPECT_LE(s.g.Limit(1), .5f);
  s.tick(.5f, {}, 40, false);
  EXPECT_LE(s.g.Limit(.9f), .2f);
  s.tick(.5f, {}, 80, false);
  EXPECT_EQ(s.g.Limit(1), 0);
  s.run(20, .8f);
  EXPECT_TRUE(s.g.Blocked());
}
TEST(Protection, NoImplicitRearm) {
  Stand s;
  s.arm();
  s.f.fault_code = 241;
  s.f.temp_fet_c = 81;
  s.f.input_voltage_v = 10;
  s.tick(.9f);
  const auto mask = EscFault | FetHot | LowV;
  EXPECT_EQ(s.g.Result().first, mask);
  s.g.Step({s.t + 201, nullptr, s.e, 1, 1, 0, false, true, {}});
  EXPECT_EQ(s.g.Result().state, State::Latched);
  EXPECT_EQ(s.g.Result().reasons & (Lost | Link | mask), Lost | Link | mask);
  EXPECT_EQ(s.g.Result().fault, 241);
  s.t += 201;
  s.f.temp_fet_c = 30;
  s.f.input_voltage_v = 12;
  s.f.fault_code = 0;
  s.run(20, .8f);
  s.tick(.8f, {Action::Reset, true});
  EXPECT_TRUE(s.g.Blocked());
  s.run(20);
  s.tick(0, {Action::Reset, false});
  EXPECT_EQ(s.g.Result().state, State::Latched);
  s.tick();
  s.tick(0, {Action::Reset, true});
  EXPECT_EQ(s.g.Result().state, State::Disarmed);
  s.tick(0, {Action::Arm});
  EXPECT_TRUE(s.g.Blocked());
  s.run(75);
  s.arm();
  EXPECT_EQ(s.g.Result().first, mask);
}
TEST(Protection, ThermalVoltageAndHysteresis) {
  Stand s;
  s.arm();
  s.f.temp_fet_c = 60;
  s.tick();
  EXPECT_EQ(s.g.Result().state, State::Warning);
  s.f.temp_fet_c = 68;
  s.f.input_voltage_v = 10.44f;
  s.tick(.9f);
  EXPECT_NEAR(s.g.Limit(.9f), .8f, .001f);
  s.run(3, .9f);
  EXPECT_NEAR(s.g.Limit(.9f), .4f, .001f);
  EXPECT_FLOAT_EQ(s.g.Limit(.2f), .2f);
  for (int i = -1000; i <= 1000; ++i) {
    float t = i * .001f;
    float y = s.g.Apply(t);
    EXPECT_LE(std::abs(y), std::abs(t));
    EXPECT_GE(t * y, 0);
    EXPECT_LE(std::abs(y), .401f);
  }
  s.f.temp_fet_c = 58;
  s.f.input_voltage_v = 11.2f;
  s.run(30);
  EXPECT_TRUE(s.g.Result().reasons & LowV);
  s.f.temp_fet_c = 55;
  s.f.input_voltage_v = 11.4f;
  s.run(40, .9f);
  EXPECT_NEAR(s.g.Limit(1), .4f, .001f);
  s.run(18);
  EXPECT_LT(s.g.Limit(1), .6f);
  s.run(50);
  EXPECT_EQ(s.g.Limit(1), 1);
  s.f.temp_fet_c = 80;
  s.tick();
  EXPECT_EQ(s.g.Result().state, State::Latched);
}
TEST(Protection, FaultIndependentOfSensors) {
  Stand s;
  s.arm();
  s.f.temp_fet_c = NAN;
  s.f.erpm = NAN;
  s.f.input_voltage_v = NAN;
  s.f.fault_code = 255;
  s.tick(1);
  EXPECT_TRUE(s.g.Result().reasons & Invalid);
  EXPECT_EQ(s.g.Result().state, State::Latched);
  EXPECT_EQ(s.g.Result().first, EscFault);
}
TEST(Protection, BrakeAndCharge) {
  auto p = Fixture();
  p.map = Map::BrakeOnly;
  p.charge_a = 1;
  Stand s(p);
  s.arm();
  s.f.temp_fet_c = 74;
  s.tick();
  EXPECT_EQ(s.g.Limit(-1), -1);
  EXPECT_NEAR(s.g.Limit(1), .4, .001);
  s.f.input_voltage_v = 12.5f;
  s.tick();
  EXPECT_EQ(s.g.Limit(-1), 0);
  s.f.input_current_a = -1.1f;
  s.tick();
  EXPECT_TRUE(s.g.Result().first & Charge);
  Stand noCharge;
  noCharge.arm();
  noCharge.f.input_current_a = -.01f;
  noCharge.tick();
  EXPECT_EQ(noCharge.g.Result().state, State::Latched);
}
TEST(Protection, MotorSensorAndSoc) {
  auto p = Fixture();
  p.require_motor = true;
  Stand s(p);
  s.tick();
  EXPECT_TRUE(s.g.Result().reasons & Invalid);
  s.f.motor_sensor = s.f.motor_temp_valid = true;
  s.arm();
  s.e.soc = .09f;
  s.e.flags = SocKnown;
  s.tick();
  EXPECT_EQ(s.g.Result().state, State::Normal);
  s.e.quality = static_cast<uint8_t>(EnergyQuality::Calibrated);
  s.tick();
  EXPECT_TRUE(s.g.Result().reasons & LowSoc);
  s.f.temp_motor_c = 85;
  s.tick();
  EXPECT_TRUE(s.g.Result().first & MotorHot);
}
TEST(Protection, ReversedMotorUsesVehicleDirection) {
  auto p = Fixture();
  p.motor.reversed = true;
  for (float sign : {-1.f, 1.f}) {
    Stand correct(p);
    correct.arm();
    correct.f.erpm = -500 * sign;
    correct.tick(.6f * sign);
    EXPECT_FALSE(correct.g.Blocked());
    Stand wrong(p);
    wrong.arm();
    wrong.f.erpm = 500 * sign;
    wrong.tick(.6f * sign);
    EXPECT_TRUE(wrong.g.Result().first & WrongWay);
    Stand held(p);
    held.arm();
    held.f.erpm = 270 * sign;
    held.run(3, .6f * sign);
    EXPECT_FALSE(held.g.Blocked());
    held.tick(.6f * sign, {}, 10, false);
    EXPECT_TRUE(held.g.Result().first & WrongWay);
    Stand speed(p);
    speed.arm();
    speed.f.erpm = sign > 0 ? -26000 : 13000;
    speed.tick();
    EXPECT_TRUE(speed.g.Result().first & (sign > 0 ? ForwardRpm : ReverseRpm));
  }
}
TEST(Protection, StartAndOverspeed) {
  Stand s;
  s.arm();
  s.f.erpm = -292;
  s.tick(.6f);
  s.f.erpm = 0;
  s.tick(.6f);
  EXPECT_FALSE(s.g.Blocked());
  s.f.erpm = -292;
  s.run(6, .6f);
  EXPECT_TRUE(s.g.Result().first & WrongWay);
  Stand immediate;
  immediate.arm();
  immediate.f.erpm = -400;
  immediate.tick(.6f);
  EXPECT_TRUE(immediate.g.Result().first & WrongWay);
  Stand b;
  b.arm();
  b.f.motor_current_a = 7;
  b.run(16, .7f);
  EXPECT_TRUE(b.g.Result().first & Stall);
  for (float rpm : {-13000.f, 26000.f}) {
    Stand a;
    a.arm();
    a.f.erpm = rpm;
    a.tick();
    EXPECT_TRUE(a.g.Result().first & (rpm < 0 ? ReverseRpm : ForwardRpm));
  }
}
}  // namespace
}  // namespace rc_vehicle::protection
