#include <iostream>

#include "drive_protection.hpp"
#include "telemetry_builder.hpp"

// 500 Hz decisions on the same held 50 Hz ESC snapshots as firmware.
// The synthetic approvals below only exist in the host binary.
int ReplayProtection() {
  using namespace rc_vehicle;
  using namespace rc_vehicle::protection;
  Profile p = Bench(MotorConfig::Defaults(MotorProfile::VescPwm));
  p.mode = Mode::Active;
  p.map = Map::Bidirectional;
  p.verified = p.journal_ready = true;
  p.chassis = p.drive = p.battery = p.pack = 1;
  Guard g(p);
  EnergyLog energy{.pack = 1, .revision = 1};
  EscTelemetry f{.electrical_valid = true, .fet_valid = true};
  uint32_t now = 0;
  unsigned sample, fault, link, arm;
  float request, applied = 0;
  EscTelemetry next = f;
  while (std::cin >> sample >> request >> link >> arm >> next.input_voltage_v >>
         next.input_current_a >> next.motor_current_a >> next.erpm >>
         next.temp_fet_c >> fault) {
    if (sample) {
      next.sequence = f.sequence + 1;
      f = next;
      f.rx_us = now * 1000ull;
      f.fault_code = static_cast<uint8_t>(fault);
    }
    f.age_ms = now - f.rx_us / 1000;
    const auto* esc = f.sequence && f.age_ms <= 200 ? &f : nullptr;
    g.Step({now,
            esc,
            energy,
            request,
            request,
            applied,
            link != 0,
            !link,
            {arm ? Action::Arm : Action::None, false}});
    const float target = g.Apply(request);
    if (!link || g.Blocked())
      applied = 0;
    else if (now % 20 == 0)
      applied = target;
    else
      applied = g.Limit(applied);
    g.Record(applied);
    TelemetryLogFrame frame{};
    frame.ts_ms = now;
    if (esc) SetLogFrameEsc(frame, f);
    frame.guard = g.Result();
    std::cout.write(reinterpret_cast<const char*>(&frame), sizeof(frame));
    now += 2;
  }
  return std::cin.eof() && now ? 0 : 2;
}
