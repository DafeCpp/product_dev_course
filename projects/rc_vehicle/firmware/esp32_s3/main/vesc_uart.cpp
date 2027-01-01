#include "vesc_uart.hpp"

#include <cstdint>

#include "battery_profiles.hpp"
#include "config.hpp"
#include "driver/uart.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"
#include "vesc_protocol.hpp"

static const char* TAG = "vesc_uart";

static constexpr uart_port_t kPort = VESC_UART_PORT;
static constexpr int kRxBufSize = 512;
// Ответ GET_VALUES ~80 байт ≈ 7 мс на 115200; запас на обработку в VESC.
static constexpr uint32_t kResponseTimeoutMs = 15;

static portMUX_TYPE s_lock = portMUX_INITIALIZER_UNLOCKED;
static rc_vehicle::EscTelemetry s_last{};
static int64_t s_last_us = 0;  // 0 — ответов ещё не было
static bool s_started = false;
static uint32_t s_session = 0;

namespace {
using namespace rc_vehicle;
EnergyMeter meter;
EnergySnapshot published;
uint32_t boot_id;
struct Command {
  bool reset;
  const PackProfile* profile;
  std::optional<float> initial;
};
std::optional<Command> pending;

void Publish(EscTelemetry* f) {
  const uint64_t now = esp_timer_get_time();
  meter.Update(now, f);
  taskENTER_CRITICAL(&s_lock);
  if (f) {
    s_last = *f;
    s_last_us = f->rx_us;
  }
  published = meter.Snapshot();
  published.log.boot = boot_id;
  taskEXIT_CRITICAL(&s_lock);
}

// Diagnostic only. A reboot cannot prove that the same pack is connected.
void CheckpointTask(void*) {
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(300000));
    taskENTER_CRITICAL(&s_lock);
    auto log = published.log;
    taskEXIT_CRITICAL(&s_lock);
    if (!log.segment) continue;
    nvs_handle_t handle;
    auto err = nvs_open("energy", NVS_READWRITE, &handle);
    if (err == ESP_OK) {
      err = nvs_set_blob(handle, "trip_v1", &log, sizeof(log));
      if (err == ESP_OK) err = nvs_commit(handle);
      nvs_close(handle);
    }
    if (err != ESP_OK)
      ESP_LOGW(TAG, "energy checkpoint: %s", esp_err_to_name(err));
  }
}
}  // namespace

bool VescTripCommand(bool reset, uint32_t pack, std::optional<float> soc) {
  if (!s_started || (soc && (!(*soc >= 0 && *soc <= 1) || !pack))) return false;
  const rc_vehicle::PackProfile* p = nullptr;
  for (const auto& item : rc_vehicle::kBatteryProfiles)
    if (item.id == pack) {
      if (p || !item.Valid() || item.origin == rc_vehicle::Origin::Synthetic)
        return false;
      p = &item;
    }
  if (pack && !p) return false;
  taskENTER_CRITICAL(&s_lock);
  bool ok = !pending.has_value();
  if (ok) pending = Command{reset, p, soc};
  taskEXIT_CRITICAL(&s_lock);
  return ok;
}

static bool PollOnce(rc_vehicle::vesc::PacketParser& parser) {
  uint8_t req[8];
  const size_t req_len = rc_vehicle::vesc::BuildGetValuesRequest(req);
  if (req_len == 0) return false;

  // Хвост прошлого ответа (пришёл после таймаута) не должен склеиться с новым.
  uart_flush_input(kPort);
  parser.Reset();
  const int64_t request_us = esp_timer_get_time();
  if (uart_write_bytes(kPort, req, req_len) != static_cast<int>(req_len))
    return false;

  const int64_t deadline_us =
      esp_timer_get_time() + static_cast<int64_t>(kResponseTimeoutMs) * 1000;
  uint8_t buf[64];
  while (true) {
    const int64_t left_us = deadline_us - esp_timer_get_time();
    if (left_us <= 0) return false;
    const TickType_t ticks =
        pdMS_TO_TICKS(static_cast<uint32_t>(left_us / 1000) + 1);
    const int n = uart_read_bytes(kPort, buf, sizeof(buf), ticks);
    if (n <= 0) continue;
    for (int i = 0; i < n; ++i) {
      const auto payload = parser.Feed(buf[i]);
      if (!payload) continue;
      auto telem = rc_vehicle::vesc::ParseGetValues(*payload);
      if (!telem) continue;  // чужой пакет — ждём свой до дедлайна
      const int64_t now_us = esp_timer_get_time();
      telem->sequence = s_last.sequence + 1;
      telem->session = s_session;
      telem->rx_us = now_us;
      telem->rtt_us = now_us - request_us;
      telem->motor_sensor = rc_vehicle::kMotorThermistorInstalled;
      telem->motor_temp_valid =
          telem->motor_sensor && rc_vehicle::kMotorThermistorVerified &&
          telem->temp_motor_c >= -40 && telem->temp_motor_c <= 200;
      Publish(&*telem);
      return true;
    }
  }
  return false;
}

static void VescPollTask(void* arg) {
  (void)arg;
  rc_vehicle::vesc::PacketParser parser;
  // A new task has its own sequence space. Do not republish a cached reply.
  taskENTER_CRITICAL(&s_lock);
  ++s_session;
  s_last = {};
  s_last_us = 0;
  taskEXIT_CRITICAL(&s_lock);
  boot_id = esp_random();
  meter.Start(esp_timer_get_time());
  TickType_t last_wake = xTaskGetTickCount();
  uint32_t polls = 0;
  for (;;) {
    vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(VESC_POLL_INTERVAL_MS));
    taskENTER_CRITICAL(&s_lock);
    auto cmd = pending;
    pending.reset();
    taskEXIT_CRITICAL(&s_lock);
    if (cmd) {
      auto now = esp_timer_get_time();
      if (cmd->reset)
        meter.ResetTrip(now);
      else {
        meter.End(now);
        meter.Start(now, cmd->profile, cmd->initial);
      }
      // Publish with the next poll result. A statistics command must never
      // invalidate the rotor sample used by the control loop.
    }
    if (!PollOnce(parser)) Publish(nullptr);
    // Раз в ~10 с — счётчик битых кадров: помогает отличить помехи на линии
    // от неподключённого/неверно настроенного VESC (тогда ответов нет вовсе).
    if (++polls % (10000 / VESC_POLL_INTERVAL_MS) == 0 &&
        parser.ErrorCount() > 0) {
      ESP_LOGW(TAG, "bad frames so far: %lu",
               (unsigned long)parser.ErrorCount());
    }
  }
}

int VescUartInit(void) {
  if (s_started) return 0;

  uart_config_t cfg = {};
  cfg.baud_rate = VESC_UART_BAUD;
  cfg.data_bits = UART_DATA_8_BITS;
  cfg.parity = UART_PARITY_DISABLE;
  cfg.stop_bits = UART_STOP_BITS_1;
  cfg.flow_ctrl = UART_HW_FLOWCTRL_DISABLE;
  cfg.source_clk = UART_SCLK_DEFAULT;

  esp_err_t e = uart_driver_install(kPort, kRxBufSize, 0, 0, nullptr, 0);
  if (e != ESP_OK) {
    ESP_LOGE(TAG, "uart_driver_install failed: %s", esp_err_to_name(e));
    return -1;
  }
  e = uart_param_config(kPort, &cfg);
  if (e == ESP_OK) {
    e = uart_set_pin(kPort, VESC_UART_TX_PIN, VESC_UART_RX_PIN,
                     UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
  }
  if (e != ESP_OK) {
    ESP_LOGE(TAG, "UART config failed: %s", esp_err_to_name(e));
    uart_driver_delete(kPort);
    return -1;
  }

  // core 0, низкий приоритет: не конкурирует с control loop на core 1.
  if (xTaskCreatePinnedToCore(&VescPollTask, "vesc_poll", 5120, nullptr, 3,
                              nullptr, 0) != pdPASS) {
    ESP_LOGE(TAG, "Failed to create poll task");
    uart_driver_delete(kPort);
    return -1;
  }

  if (xTaskCreatePinnedToCore(CheckpointTask, "energy_nvs", 4096, nullptr, 1,
                              nullptr, 0) != pdPASS)
    ESP_LOGW(TAG, "energy checkpoints disabled");
  s_started = true;
  ESP_LOGI(TAG, "VESC telemetry: UART%d %d baud, TX=%d RX=%d, every %d ms",
           (int)kPort, VESC_UART_BAUD, (int)VESC_UART_TX_PIN,
           (int)VESC_UART_RX_PIN, VESC_POLL_INTERVAL_MS);
  return 0;
}

std::optional<rc_vehicle::EscTelemetry> VescUartGetTelemetry(
    rc_vehicle::EnergySnapshot& energy) {
  if (!s_started) return std::nullopt;

  taskENTER_CRITICAL(&s_lock);
  energy = published;
  const rc_vehicle::EscTelemetry last = s_last;
  const int64_t last_us = s_last_us;
  taskEXIT_CRITICAL(&s_lock);

  if (last_us == 0) return std::nullopt;
  const int64_t age_ms = (esp_timer_get_time() - last_us) / 1000;
  energy.age_ms = age_ms;
  if (age_ms > VESC_TELEM_STALE_MS) {
    energy.log.flags &= ~rc_vehicle::Electrical;
    energy.log.quality = static_cast<uint8_t>(rc_vehicle::EnergyQuality::Stale);
    energy.log.reason = static_cast<uint8_t>(rc_vehicle::EnergyReason::Timeout);
    return std::nullopt;
  }

  rc_vehicle::EscTelemetry out = last;
  out.age_ms = static_cast<uint32_t>(age_ms);
  return out;
}
