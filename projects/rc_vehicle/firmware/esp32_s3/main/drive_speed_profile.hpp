#pragma once
#include "drive_speed.hpp"

namespace rc_vehicle {
// LOS-594 companion, independent of motor_cfg/cfg v1. No measured rollout
// yet. Generate a vehicle-specific replacement only for the matching chassis.
inline constexpr DriveSpeedProfile kDriveSpeedProfile{};
}  // namespace rc_vehicle
