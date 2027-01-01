#pragma once

#include <array>
#include <cstdint>

namespace rc_vehicle {

/**
 * @brief Телеметрия ESC (LOS-19)
 *
 * Не зависит от протокола: сейчас заполняется из ответа VESC COMM_GET_VALUES
 * по UART, но тот же снимок подойдёт и для другого ESC с телеметрией.
 * POD — копируется в TelemetrySnapshot.
 */
struct EscTelemetry {
  float erpm{0.0f};             ///< Электрические обороты [об/мин]
  float input_voltage_v{0.0f};  ///< Напряжение батареи на входе ESC [В]
  float motor_current_a{0.0f};  ///< Средний ток мотора [А]
  float input_current_a{0.0f};  ///< Средний ток батареи [А]
  float duty{0.0f};             ///< Скважность [-1..1]
  float temp_fet_c{0.0f};       ///< Температура силовых ключей [°C]
  float temp_motor_c{0.0f};     ///< Температура мотора [°C] (без датчика ~0)
  int32_t tachometer{0};        ///< Счётчик коммутаций (6 на эл. оборот)
  uint8_t fault_code{0};        ///< Код ошибки ESC (0 — нет ошибки)
  uint32_t age_ms{0};           ///< Возраст снимка на момент чтения [мс]
  uint64_t rx_us{};             // Complete CRC-valid reply, monotonic clock
  uint32_t sequence{}, session{}, rtt_us{};
  float avg_id{}, avg_iq{};
  // Signed wire ticks, in order Ah out/in, Wh out/in (1 tick = 1e-4).
  std::array<int32_t, 4> counters{};
  int32_t tachometer_abs{};
  bool electrical_valid{}, fet_valid{}, motor_sensor{}, motor_temp_valid{};
};

}  // namespace rc_vehicle
