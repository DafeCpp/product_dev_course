#include <gtest/gtest.h>

#include <cmath>

#include "energy_meter.hpp"

namespace rc_vehicle {
namespace {
PackProfile Fixture() {
  return {17,
          2,
          Chemistry::LiPo,
          3,
          3,
          3,
          .05f,
          0,
          1,
          0,
          .1f,
          2,
          .02f,
          {{{0, 9.9f}, {.5f, 11.5f}, {1, 12.6f}}},
          3,
          Origin::Synthetic,
          true,
          false,
          "bench",
          "fixture",
          "2026-01-01"};
}
class EnergyTest : public ::testing::Test {
 protected:
  PackProfile p = Fixture();
  EnergyMeter m;
  EscTelemetry f{
      .input_voltage_v = 12, .rx_us = 1000, .electrical_valid = true};
  void SetUp() override { ASSERT_TRUE(m.Start(1000, &p, .8f)); }
  const EnergyLog& Tick(float current, uint32_t dt = 20000) {
    f.input_current_a = current;
    f.rx_us += dt;
    ++f.sequence;
    m.Update(f.rx_us, &f);
    return m.Snapshot().log;
  }
};
TEST_F(EnergyTest, ReferenceWindowsAndReset) {
  Tick(5, 0);
  for (int i = 0; i < 6000; i++) {
    Tick(5);
    for (int k = 1; k < 10; k++) m.Update(f.rx_us + k * 2000, &f);
  }
  auto a = m.Snapshot();
  EXPECT_FLOAT_EQ(a.log.watts, 60);
  EXPECT_NEAR(a.log.out_ah * 1000, 166.667, .001);
  EXPECT_FLOAT_EQ(a.log.out_wh, 2);
  EXPECT_GT(a.minutes, 0);
  for (int i = 0; i < 1500; i++) Tick(-2);
  auto b = m.Snapshot();
  EXPECT_FLOAT_EQ(b.log.watts, -24);
  EXPECT_NEAR(b.log.in_ah * 1000, 16.667, .001);
  EXPECT_NEAR(b.log.in_wh, .2, 1e-6);
  EXPECT_NEAR(b.log.soc, .75, 1e-6);
  EXPECT_NEAR(b.mean_w, 43.2, 1e-5);
  EXPECT_EQ(b.return_w, 24);
  EXPECT_EQ(b.log.covered_s, 150);
  m.ResetTrip(f.rx_us);
  m.Update(f.rx_us, &f);
  EXPECT_NEAR(m.Snapshot().log.soc, .75, 1e-6);
  EXPECT_EQ(m.Snapshot().log.out_ah, 0);
  EXPECT_TRUE(m.Snapshot().log.flags & SocKnown);
  m.End(f.rx_us);
  Tick(4);
  EXPECT_EQ(m.Snapshot().log.out_wh, 0);
  ASSERT_TRUE(m.Start(f.rx_us));
  EXPECT_FALSE(Tick(0).flags & SocKnown);
}
TEST_F(EnergyTest, MissingWindowsAndCounters) {
  f.counters = {100, 200, 300, 400};
  Tick(1, 0);
  f.counters[0] += 1;
  auto a = Tick(1);
  EXPECT_NEAR(a.esc_delta[0], .0001, 1e-8);
  m.Update(f.rx_us + 300000, nullptr);
  EXPECT_EQ(m.Snapshot().log.quality, static_cast<int>(EnergyQuality::Stale));
  EXPECT_FALSE(m.Snapshot().log.flags & Electrical);
  f.counters[2] += 100;
  auto b = Tick(5, 320000);
  EXPECT_EQ(b.segment, 2u);
  EXPECT_FLOAT_EQ(b.out_wh, a.out_wh);
  EXPECT_NEAR(b.missing_s, .32, .0001);
  EXPECT_FLOAT_EQ(b.esc_delta[2], 0);
  f.counters = {};
  EXPECT_EQ(Tick(5).segment, 3u);
  ++f.session;
  f.sequence = 0;
  EXPECT_EQ(Tick(5).segment, 4u);
  ++f.sequence;
  EXPECT_EQ(Tick(5).segment, 5u);
  f.counters[1] = INT32_MAX;
  EXPECT_EQ(Tick(5).segment, 6u);
  f.counters[1] = INT32_MIN;
  EXPECT_EQ(Tick(5).segment, 7u);
  EXPECT_FLOAT_EQ(m.Snapshot().log.out_wh, a.out_wh);
}
TEST_F(EnergyTest, WindowMeanAndJitter) {
  f.fault_code = 3;
  f.erpm = -4000;
  f.motor_current_a = -9;
  f.sequence = UINT32_MAX - 1;
  Tick(0, 0);
  EXPECT_EQ(Tick(2, 17000).watts, 24);
  auto l = Tick(-1, 23000);
  EXPECT_NEAR(l.out_wh, 24 * .017 / 3600, 1e-10);
  EXPECT_NEAR(l.in_wh, 12 * .023 / 3600, 1e-10);
  f.input_voltage_v = NAN;
  EXPECT_FALSE(Tick(1).flags & Electrical);
  f.input_voltage_v = 11;
  EXPECT_FLOAT_EQ(Tick(5).out_wh, l.out_wh);
  EXPECT_EQ(m.Snapshot().min_ms, f.rx_us / 1000);
}
TEST_F(EnergyTest, LongSmallCurrentWithAux) {
  p.aux_a = .15f;
  m.Start(1000, &p, .8f);
  Tick(.05f, 0);
  for (int i = 0; i < 180000; i++) Tick(.05f);
  const auto& l = m.Snapshot().log;
  EXPECT_NEAR(l.out_ah, .05, 1e-7);
  EXPECT_EQ(l.esc_delta[0], 0);
  EXPECT_NEAR(l.soc, .8 - .2 / 3, 1e-6);
}
TEST_F(EnergyTest, RestAndProfileGuards) {
  EXPECT_NEAR(p.ReserveWh(.5f), 16.05, .001);
  EXPECT_NEAR(p.Voltage(.5f) - 5 * p.ohm, 11.25, .001);
  p.curve[1].volts = 9.9f;
  EXPECT_FALSE(p.FromRest(9.9f));
  p.curve[1].volts = 9;
  EXPECT_FALSE(m.Start(0, &p));
  p = Fixture();
  p.calibrated = true;
  EXPECT_FALSE(m.Start(0, &p));
  p.origin = Origin::Measured;
  ASSERT_TRUE(m.Start(1000, &p));
  f.input_voltage_v = 11.25;
  for (int i = 0; i < 200; i++) Tick(5);
  EXPECT_FALSE(m.Snapshot().log.flags & SocKnown);
  f.input_voltage_v = 11.5;
  for (int i = 0; i < 120; i++) Tick(0);
  EXPECT_NEAR(m.Snapshot().log.soc, .5, 1e-5);
  EXPECT_EQ(m.Snapshot().log.quality,
            static_cast<int>(EnergyQuality::Calibrated));
  ASSERT_TRUE(m.Start(f.rx_us, &p, 0));
  Tick(5);
  EXPECT_TRUE(Tick(5).flags & Outside);
  EXPECT_EQ(m.Snapshot().log.soc, 0);
}
}  // namespace
}  // namespace rc_vehicle

namespace rc_vehicle {
TEST_F(EnergyTest, SingleDroppedPollEvenWithShortRoundTrip) {
  Tick(5, 0);
  m.Update(f.rx_us + 22000, nullptr);
  EXPECT_FALSE(m.Snapshot().log.flags & Electrical);
  auto l = Tick(5, 39000);
  EXPECT_FLOAT_EQ(l.out_ah, 0);
  EXPECT_EQ(l.segment, 2u);
  EXPECT_NEAR(l.missing_s, .039, 1e-6);
  EXPECT_TRUE(l.flags & Incomplete);
}
TEST_F(EnergyTest, ZeroAndUnknownAreDifferent) {
  m.Start(f.rx_us);
  EXPECT_EQ(m.Snapshot().log.quality, static_cast<int>(EnergyQuality::None));
  auto l = Tick(0);
  EXPECT_TRUE(l.flags & Electrical);
  EXPECT_FALSE(l.flags & SocKnown);
  EXPECT_EQ(l.quality, static_cast<int>(EnergyQuality::Trip));
  EXPECT_FLOAT_EQ(l.watts, 0);
  EXPECT_EQ(m.Snapshot().minutes, 0);
}
TEST_F(EnergyTest, NoAutomaticChargeOnBootOrPackSwap) {
  Tick(5);
  auto replacement = p;
  replacement.id = 100;
  EXPECT_TRUE(m.Start(f.rx_us, &replacement));
  auto l = Tick(5);
  EXPECT_EQ(l.pack, 100u);
  EXPECT_FALSE(l.flags & SocKnown);
  EXPECT_EQ(l.segment, 1u);
  EXPECT_EQ(l.out_ah, 0);
  EXPECT_FALSE(m.Start(f.rx_us, nullptr, 1));
  EXPECT_FALSE(m.Start(f.rx_us, &p, NAN));
  EnergyMeter boot;
  EXPECT_TRUE(boot.Start(0, &p));
  EXPECT_FALSE(boot.Snapshot().log.flags & SocKnown);
}
}  // namespace rc_vehicle
