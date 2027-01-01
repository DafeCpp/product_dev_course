#include <iostream>

#include "energy_meter.hpp"
#include "telemetry_builder.hpp"

// Run the same energy meter and binary log layout as the ESP. The caller
// supplies the received stream, never the battery's ground truth.
int ReplayEnergy() {
  using namespace rc_vehicle;
  constexpr PackProfile synthetic{17,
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
  EnergyMeter m;
  EscTelemetry f{};
  bool first = true;
  while (std::cin >> f.rx_us >> f.sequence >> f.session >> f.input_voltage_v >>
         f.input_current_a) {
    if (first) {
      m.Start(f.rx_us, &synthetic, .8f);
      first = false;
    }
    f.electrical_valid = true;
    m.Update(f.rx_us, &f);
    TelemetryLogFrame frame{};
    SetLogFrameEsc(frame, f);
    frame.ts_ms = f.rx_us / 1000;
    frame.drive.sequence = f.sequence;
    frame.drive.rx_ms = frame.ts_ms;
    frame.energy = m.Snapshot().log;
    std::cout.write(reinterpret_cast<const char*>(&frame), sizeof(frame));
  }
  return std::cin.eof() && !first ? 0 : 2;
}
