// Fixed-input SIL replay. Only the Python scorer sees chassis ground truth.
#include <cmath>
#include <iomanip>
#include <iostream>

#include "vehicle_state_estimator.hpp"

int ReplayDriveSpeed() {
  using namespace rc_vehicle;
  int mode, pairs;
  if (!(std::cin >> mode >> pairs) || mode < 0 || mode > 2 ||
      (pairs != 1 && pairs != 2))
    return 2;
  const bool hsp = pairs == 1;
  VehicleEkf ekf;
  ImuCalibration calibration;
  MadgwickFilter ahrs;
  VehicleStateEstimator estimator(calibration, ahrs, ekf);
  VehicleStateEstimatorInput in{};
  in.filter.ekf_enabled = true;
  in.filter.tilt_comp_enabled = true;
  in.filter.nhc_enabled = true;
  in.ekf_available = true;
  in.dt_ms = 2;
  in.drive.profile = {1,
                      true,
                      static_cast<SpeedMode>(mode),
                      hsp ? "hsp_flying_fish_1" : "himoto_sct16",
                      "fixture",
                      "SIL",
                      pairs,
                      hsp ? 1102.f / 169 : 11.08f,
                      hsp ? 0.0325f : 0.036f,
                      1,
                      true};
  SensorSnapshot sensors{};
  sensors.imu_enabled = true;
  uint32_t now = 0, seq = 0, rtt;
  int event;
  float throttle, steer, ax, az, yaw, erpm, ay, gy;
  std::cout << std::setprecision(9);
  while (std::cin >> throttle >> steer >> ax >> az >> yaw >> event >> erpm >>
         rtt >> ay >> gy) {
    now += 2;
    in.applied_throttle = in.motor_model_throttle = throttle;
    in.applied_steering = steer;
    sensors.imu_data = {.ax = ax, .ay = ay, .az = az, .gy = gy, .gz = yaw};
    sensors.filtered_gz = yaw;
    if (event) {
      in.drive.esc =
          EscTelemetry{.erpm = erpm,
                       .fault_code = static_cast<uint8_t>(event == 2),
                       .rx_us = now * 1000u,
                       .sequence = ++seq,
                       .rtt_us = rtt};
    } else if (in.drive.esc) {
      in.drive.esc->age_ms += 2;
      if (in.drive.esc->age_ms > 200) in.drive.esc.reset();
    }
    const auto state = estimator.Update(sensors, in);
    const auto& d = state.drive;
    std::cout << state.vx_ms << ' ' << static_cast<int>(d.tick) << ' '
              << static_cast<int>(d.source) << ' ' << d.accepted << ' '
              << d.rejected << ' ' << state.ekf_diverged << '\n';
  }
  return std::cin.eof() ? 0 : 2;
}
