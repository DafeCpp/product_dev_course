#include <gtest/gtest.h>

#include <cmath>

#include "vehicle_state_estimator.hpp"

namespace rc_vehicle {
namespace {
constexpr DriveSpeedProfile kHsp{1,
                                 true,
                                 SpeedMode::Fused,
                                 "hsp_flying_fish_1",
                                 "test",
                                 "synthetic",
                                 1,
                                 1102.f / 169,
                                 .0325f,
                                 1,
                                 true};

TEST(DriveSpeed, ConversionAndProfileValidation) {
  auto p = kHsp;
  EXPECT_NEAR(p.Speed(11020), 5.752f, .002f);
  EXPECT_NEAR(p.Speed(-11020), -5.752f, .002f);
  p.sign = -1;
  p.gear_ratio *= 2;
  EXPECT_NEAR(p.Speed(11020), -2.876f, .001f);
  p.vehicle_id = "himoto_sct16";
  EXPECT_FALSE(p.Valid());
  p.pole_pairs = 2;
  p.sign = 1;
  EXPECT_NEAR(p.Speed(18954) * 60 * p.gear_ratio / (6.2831853f * p.radius_m),
              9477, .002);
  p.confirmed = false;
  EXPECT_FALSE(p.Valid());
  p.mode = SpeedMode::Shadow;
  EXPECT_TRUE(p.Valid());
  for (float v : {0.f, -1.f, NAN, INFINITY}) {
    auto q = p;
    q.radius_m = v;
    EXPECT_FALSE(q.Valid());
    q = p;
    q.gear_ratio = v;
    EXPECT_FALSE(q.Valid());
  }
  p.sign = 0;
  EXPECT_FALSE(p.Valid());
  p = kHsp;
  p.vehicle_id = "other";
  EXPECT_FALSE(p.Valid());
  p = kHsp;
  p.version = 2;
  EXPECT_FALSE(p.Valid());
  p = kHsp;
  p.pole_pairs = 0;
  EXPECT_FALSE(p.Valid());
}

class RotorTest : public ::testing::Test {
 protected:
  DriveSpeedFusion fusion;
  VehicleEkf ekf;
  DriveSpeedInput in{kHsp, EscTelemetry{}};
  DriveSpeedLog Tick(bool slide = false, float steering = 0) {
    fusion.Update(ekf, in, 0, 4, true, 0, steering, slide, 2);
    return fusion.Log();
  }
  DriveSpeedLog Frame(float rpm = 1000, bool slide = false,
                      float steering = 0) {
    in.esc->sequence++;
    in.esc->rx_us += 20000;
    in.esc->erpm = rpm;
    return Tick(slide, steering);
  }
  void Start() {
    ekf.Predict(5, 0, .1f);  // rolling before the first UART reply
    Frame();
    Frame();
    Frame();
    Frame();
  }
};

TEST_F(RotorTest, OncePerFrameAt500HzWith100HzLog) {
  ekf.Predict(5, 0, .1f);
  Frame();
  Frame();
  int updates = 0, logs = 0;
  for (int i = 0; i < 5000; i++) {
    auto d = i % 10 == 0 ? Frame() : Tick();
    if (d.source == SpeedSource::Rotor) ++updates;
    if (i % 10) {
      ASSERT_EQ(d.source, SpeedSource::Predict);
      ASSERT_EQ(d.tick, SpeedReason::Duplicate);
    }
    if (i % 5 == 4) {
      ++logs;
      ASSERT_EQ(d.reason, SpeedReason::Accepted);
      ASSERT_GT(d.variance, 0);
    }
  }
  EXPECT_EQ(logs, 1000);
  EXPECT_EQ(updates, 500);
  EXPECT_EQ(fusion.Log().accepted, 500u);
  EXPECT_EQ(fusion.Log().received, 502u);
}

TEST_F(RotorTest, FrameWatermarkSurvivesResetAndProfileChanges) {
  in.esc->sequence = UINT32_MAX - 2;
  Start();
  EXPECT_EQ(fusion.Log().accepted, 2u);
  fusion.Reset();
  EXPECT_EQ(Tick().tick, SpeedReason::Duplicate);
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  in.esc->sequence -= 2;
  in.esc->rx_us += 1;
  EXPECT_EQ(Tick().tick, SpeedReason::Order);
  in.esc->session++;
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  in.profile.revision = "next";
  EXPECT_EQ(Tick().tick, SpeedReason::Duplicate);
  in.profile.sign = 0;
  EXPECT_EQ(Frame().tick, SpeedReason::Profile);
  in.profile = kHsp;
  EXPECT_EQ(Tick().tick, SpeedReason::Duplicate);
}

TEST_F(RotorTest, FreshnessFaultOutliersAndDropout) {
  Start();
  in.esc->age_ms = 30;
  in.esc->rtt_us = 10000;
  EXPECT_EQ(Frame().tick, SpeedReason::Accepted);
  in.esc->rtt_us++;
  EXPECT_EQ(Frame().tick, SpeedReason::Stale);
  in.esc->age_ms = 0;
  in.esc->fault_code = 1;
  EXPECT_EQ(Frame().tick, SpeedReason::Fault);
  in.esc->fault_code = 0;
  EXPECT_EQ(Frame(NAN).tick, SpeedReason::Outlier);
  EXPECT_EQ(Frame(1e6f).tick, SpeedReason::Outlier);
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  EXPECT_EQ(Frame().tick, SpeedReason::Accepted);
  auto saved = *in.esc;
  in.esc.reset();
  for (int i = 0; i < 59; i++) EXPECT_EQ(Tick().source, SpeedSource::Predict);
  float old = ekf.GetVx();
  EXPECT_EQ(Tick().source, SpeedSource::Backup);
  EXPECT_NEAR(ekf.GetVx(), old, .041);
  in.esc = saved;
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  EXPECT_EQ(Frame().tick, SpeedReason::Acquiring);
  EXPECT_EQ(Frame().source, SpeedSource::Rotor);
}

TEST_F(RotorTest, StationaryBodyRejectsAlreadySpinningWheels) {
  for (int i = 0; i < 80; ++i) {
    EXPECT_EQ(Frame(1200).tick, SpeedReason::Outlier);
  }
  EXPECT_EQ(ekf.GetVx(), 0);
}

TEST_F(RotorTest, SpinLockDriftAndReverse) {
  Start();
  for (int i = 0; i < 50; ++i) {
    const auto d = Frame(12000);
    EXPECT_EQ(d.tick, SpeedReason::Slip);
    EXPECT_EQ(d.source, SpeedSource::Predict);
  }
  EXPECT_EQ(Frame(0).tick, SpeedReason::Slip);
  EXPECT_EQ(Frame(900, true).tick, SpeedReason::Slip);
  fusion.Reset();
  ekf.Reset();
  in.profile.vehicle_id = "himoto_sct16";
  in.profile.pole_pairs = 2;
  EXPECT_EQ(Frame(-655).tick, SpeedReason::LowRpm);
  for (int i = 0; i < 10; i++) Frame(-1200);
  EXPECT_LT(ekf.GetVx(), 0);
  auto straight = Frame(-1200);
  EXPECT_GT(Frame(-1200, false, .9f).variance, straight.variance);
}

TEST_F(RotorTest, LargeDriftReacquiresWithoutStep) {
  ekf.UpdateSpeed(2, .001f);
  for (int i = 0; i < 50; ++i) {
    float old = ekf.GetVx();
    ekf.Predict(0, 0, .002f);
    Frame();
    EXPECT_NEAR(ekf.GetVx(), old, .181f);
  }
  EXPECT_GT(fusion.Log().accepted, 0u);
  EXPECT_NEAR(ekf.GetVx(), kHsp.Speed(1000), .02);
}

TEST(DriveSpeed, ShadowAndNoUartPreserveBaseline) {
  ImuCalibration calib;
  MadgwickFilter ahrs;
  VehicleEkf base, shadow, absent;
  VehicleStateEstimator a(calib, ahrs, base), b(calib, ahrs, shadow),
      c(calib, ahrs, absent);
  VehicleStateEstimatorInput in{};
  in.dt_ms = 2;
  in.ekf_available = true;
  in.filter.ekf_enabled = true;
  SensorSnapshot s{};
  s.imu_enabled = true;
  s.imu_data.az = 1;
  for (int i = 1; i <= 1500; i++) {
    in.motor_model_counterfactual = i > 500;
    in.applied_throttle = i < 700 ? .5f : 0;
    in.motor_model_throttle = i < 700 ? .8f : 0;
    in.drive = {};
    const auto x = a.Update(s, in);
    in.drive.profile = kHsp;
    const auto z = c.Update(s, in);
    in.drive.profile.mode = SpeedMode::Shadow;
    in.drive.esc = EscTelemetry{.erpm = 1200,
                                .rx_us = static_cast<uint64_t>(i) * 2000,
                                .sequence = static_cast<uint32_t>(i)};
    const auto y = b.Update(s, in);
    ASSERT_EQ(x.vx_ms, y.vx_ms);
    ASSERT_EQ(x.vx_ms, z.vx_ms);
    ASSERT_EQ(x.vy_ms, y.vy_ms);
    ASSERT_EQ(base.GetVxVariance(), shadow.GetVxVariance());
  }
}
}  // namespace
}  // namespace rc_vehicle

namespace rc_vehicle {
TEST(DriveSpeed, CalibrationResetAndCoastingWithoutThrottle) {
  ImuCalibration calib;
  MadgwickFilter ahrs;
  VehicleEkf ekf;
  VehicleStateEstimator estimator(calib, ahrs, ekf);
  VehicleStateEstimatorInput in{};
  in.dt_ms = 2;
  in.filter.ekf_enabled = in.ekf_available = true;
  in.drive.profile = kHsp;
  SensorSnapshot s{};
  s.imu_enabled = true;
  s.imu_data.az = 1;
  in.applied_throttle = .3f;
  ekf.UpdateSpeed(.65f, .001f);
  for (uint32_t n = 1; n <= 10; n++) {
    in.drive.esc =
        EscTelemetry{.erpm = 1200, .rx_us = n * 20000, .sequence = n};
    const auto estimate = estimator.Update(s, in);
    if (n >= 3) {
      EXPECT_EQ(estimate.drive.source, SpeedSource::Rotor);
    }
  }
  in.applied_throttle = 0;
  auto coast = estimator.Update(s, in);
  EXPECT_EQ(coast.zupt_status, ZuptStatus::Rolling);
  EXPECT_GT(coast.vx_ms, .55f);
  s.imu_enabled = false;
  EXPECT_EQ(estimator.Update(s, in).drive.tick, SpeedReason::Paused);
  s.imu_enabled = true;
  const auto resumed = estimator.Update(s, in).drive;
  EXPECT_EQ(resumed.tick, SpeedReason::Duplicate);
  EXPECT_EQ(resumed.source, SpeedSource::Predict);
  EXPECT_EQ(resumed.accepted, coast.drive.accepted);
  in.speed_calibration_active = true;
  const auto paused = estimator.Update(s, in).drive;
  EXPECT_EQ(paused.tick, SpeedReason::Paused);
  EXPECT_EQ(paused.sequence, 10u);
  EXPECT_EQ(paused.rx_ms, 200u);
  EXPECT_EQ(paused.mode, SpeedMode::Fused);
  in.speed_calibration_active = false;
  estimator.OnEkfReset();
  EXPECT_EQ(estimator.Update(s, in).drive.tick, SpeedReason::Duplicate);
}
}  // namespace rc_vehicle
