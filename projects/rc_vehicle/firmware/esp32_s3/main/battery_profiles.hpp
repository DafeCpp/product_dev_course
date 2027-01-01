#pragma once
#include "energy_meter.hpp"
namespace rc_vehicle {
// Replaceable packs shared by both chassis. Add only identified physical
// packs here. An empty catalogue is deliberate until measurements exist.
inline constexpr std::array<PackProfile, 0> kBatteryProfiles{};
inline constexpr bool kMotorThermistorInstalled = false;
inline constexpr bool kMotorThermistorVerified = false;
}  // namespace rc_vehicle
