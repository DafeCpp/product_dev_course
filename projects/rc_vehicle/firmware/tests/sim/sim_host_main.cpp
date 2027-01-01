// sim_host — host-исполняемый файл прошивки для SIL-симуляции (FW-S2.1).
//
// Гоняет НАСТОЯЩИЙ ControlLoopProcessor (через VehicleControlUnified::Init() →
// HostStep): калибровка → Madgwick → EKF → стабилизация → PWM. Сенсоры/команды
// читаются построчно из stdin, выход (PWM + телеметрия) пишется в stdout.
//
// Режимы:
//   --interactive (по умолчанию) — кадр-за-кадром, flush после каждого
//       (для closed-loop SIL: Python зависит от выхода тика для следующего
//       входа).
//   --batch — прочитать весь stdin, затем вывести всё (без дедлока pipe;
//   replay).
//   --identity-calib — заменить калибровку на identity (replay «со средней
//   точки»).
//   --inverted-z-calib — replay реальных логов с перевёрнутым IMU:
//       gravity=(0,0,-1), forward=(1,0,0), нулевые bias.
//   --mag-calib ox oy oz field nx ny nz b1x b1y b1z b2x b2y b2z
//       — загрузить saved magnetometer calibration до Init().
//   --oversteer [--oversteer-slip-thresh deg]
//       [--oversteer-rate-thresh deg/s] [--oversteer-throttle-reduction 0..1]
//       — воспроизвести oversteer-конфиг, записанный в provenance эпизода.
//   --no-kids-accel-limit — выключить accel limiter детского режима (эталон
//       для SIL-сценария LOS-362).
//   --no-kids-anti-spin — выключить anti-spin детского режима и его
//       oversteer-срез газа (эталон для SIL-сценария LOS-370).
//   --start-test <straight|circle|step> [--target-accel g]
//       [--test-duration s] [--test-steering v] — запустить авто-манёвр
//       (аналог start_test по WebSocket) сразу после калибровки IMU в покое
//       (2 с); машина едет сама, RC-команды в сценарии не нужны.
//   --pitch-comp — включить pitch_comp.enabled (LOS-367, компенсация тангажа
//       на уклоне); заодно включает cfg.enabled, как --stabilize.
//   --roll-comp <gain> — включить roll_comp с коэффициентом gain (LOS-386,
//       руль вверх по поперечному склону); заодно включает cfg.enabled.
//   --slip-target-deg <deg> — slip_angle.target_deg (LOS-367); действует
//       только с --drive-mode drift (в остальных режимах slip-PID выключен).
//   --kids-preset <toddler|child|preteen> — возрастной пресет Kids Mode
//       (KidsModeConfig::ApplyPreset), LOS-367.
//   --madgwick-beta <β> — filter.madgwick_beta с выключенным adaptive β, как
//       в пункте 7.7 протокола (LOS-384).
//   --lpf-cutoff-hz <Гц> — filter.lpf_cutoff_hz, LPF gyro Z (LOS-384).
//   --com-offset <rx> <ry> — сохранённый offset IMU от центра масс [м], как
//       после прошлой калибровки (LOS-384).
//   --start-com-calib <ms> [--target-accel g] [--test-steering v]
//       [--test-duration s] — запустить калибровку offset IMU от центра масс
//       по кругу (аналог start_com_calib по WebSocket), когда логическое
//       время дойдёт до <ms>: сначала должна пройти калибровка IMU в покое.
//       |руль| и длительность круиза берутся из --test-steering и
//       --test-duration (по умолчанию 0.5 и 5 с, как в прошивке).
//   --log — печатать Log() прошивки (в т.ч. события RC-связи LOS-216) в
//       stderr с логическим временем.
//
// Время логическое: реальных пауз нет, dt берётся из кадра.

#include <cstdlib>
#include <iostream>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "stdio_platform.hpp"
#include "vehicle_control_unified.hpp"

namespace {

using rc_vehicle::VehicleControlUnified;
using rc_vehicle::sim::FormatOutputLine;
using rc_vehicle::sim::InputFrame;
using rc_vehicle::sim::OutputHeader;
using rc_vehicle::sim::ParseInputLine;
using rc_vehicle::sim::StdioPlatform;

void ApplyFrame(StdioPlatform& p, const InputFrame& f) {
  p.SetImuData(f.imu);
  p.SetMag(f.mag_present ? std::optional<MagData>{f.mag} : std::nullopt);
  p.SetRc(f.rc_present ? std::optional<rc_vehicle::RcCommand>{f.rc}
                       : std::nullopt);
  if (f.rc_pulses_present) p.SetRcPulses(f.rc_thr_pulse_us, f.rc_str_pulse_us);
  p.SetWifi(f.wifi_present ? std::optional<rc_vehicle::RcCommand>{f.wifi}
                           : std::nullopt);
  p.AdvanceTimeMs(f.dt_ms);
}

std::string StepAndFormat(VehicleControlUnified& u, StdioPlatform& p,
                          const InputFrame& f) {
  ApplyFrame(p, f);
  u.HostStep(f.dt_ms);
  return FormatOutputLine(p.GetLastSnap(), p.GetLastThrottle(),
                          p.GetLastSteering(), p.WasNeutral(), u.IsTestActive(),
                          u.IsComOffsetCalibActive());
}

}  // namespace

rc_vehicle::TestType ParseTestType(std::string_view s) {
  if (s == "circle") return rc_vehicle::TestType::Circle;
  if (s == "step") return rc_vehicle::TestType::Step;
  return rc_vehicle::TestType::Straight;
}

rc_vehicle::DriveMode ParseDriveMode(std::string_view s) {
  if (s == "kids") return rc_vehicle::DriveMode::Kids;
  if (s == "sport") return rc_vehicle::DriveMode::Sport;
  if (s == "drift") return rc_vehicle::DriveMode::Drift;
  if (s == "directlaw") return rc_vehicle::DriveMode::DirectLaw;
  return rc_vehicle::DriveMode::Normal;
}

rc_vehicle::KidsPreset ParseKidsPreset(std::string_view s) {
  if (s == "toddler") return rc_vehicle::KidsPreset::Toddler;
  if (s == "child") return rc_vehicle::KidsPreset::Child;
  if (s == "preteen") return rc_vehicle::KidsPreset::Preteen;
  std::cerr << "sim_host: неизвестный --kids-preset '" << s
            << "', используется Custom\n";
  return rc_vehicle::KidsPreset::Custom;
}

int ReplayDriveSpeed();
int ReplayEnergy();
int ReplayProtection();

int main(int argc, char** argv) {
  if (argc == 2 && std::string_view(argv[1]) == "--protection-replay")
    return ReplayProtection();
  if (argc == 2 && std::string_view(argv[1]) == "--energy-replay")
    return ReplayEnergy();
  if (argc == 2 && std::string_view(argv[1]) == "--drive-speed-replay")
    return ReplayDriveSpeed();
  bool batch = false;
  bool identity_calib = false;
  bool inverted_z_calib = false;
  std::optional<MagCalibData> mag_calib;
  rc_vehicle::DriveMode drive_mode = rc_vehicle::DriveMode::Normal;
  float speed_limit = 0.0f;
  bool stabilize = false;
  bool kids_accel_limit = true;
  bool kids_anti_spin = true;
  bool oversteer = false;
  float oversteer_slip_thresh_deg = 10.0f;
  float oversteer_rate_thresh_deg_s = 30.0f;
  float oversteer_throttle_reduction = 0.7f;
  bool start_test = false;
  bool log_to_stderr = false;
  bool pitch_comp = false;
  std::optional<float> roll_comp_gain;
  std::optional<float> slip_target_deg;
  rc_vehicle::KidsPreset kids_preset = rc_vehicle::KidsPreset::Custom;
  std::optional<float> madgwick_beta;
  std::optional<float> lpf_cutoff_hz;
  std::optional<std::pair<float, float>> com_offset;
  std::optional<uint32_t> start_com_calib_at_ms;
  // Дефолты калибровки CoM как у ComOffsetCalibration::Start(), а не как у
  // TestParams (там руль 0 и 3 с).
  float com_steering = 0.5f;
  float com_cruise_sec = 5.0f;
  rc_vehicle::TestParams test_params;
  for (int i = 1; i < argc; ++i) {
    const std::string_view a = argv[i];
    if (a == "--batch")
      batch = true;
    else if (a == "--log")
      log_to_stderr = true;
    else if (a == "--interactive")
      batch = false;
    else if (a == "--identity-calib") {
      identity_calib = true;
      inverted_z_calib = false;
    } else if (a == "--inverted-z-calib") {
      inverted_z_calib = true;
      identity_calib = false;
    } else if (a == "--mag-calib" && i + 13 < argc) {
      MagCalibData data;
      for (float& value : data.offset) value = std::strtof(argv[++i], nullptr);
      data.field_strength_mgauss = std::strtof(argv[++i], nullptr);
      for (float& value : data.normal) value = std::strtof(argv[++i], nullptr);
      for (float& value : data.basis1) value = std::strtof(argv[++i], nullptr);
      for (float& value : data.basis2) value = std::strtof(argv[++i], nullptr);
      data.valid = true;
      mag_calib = data;
    } else if (a == "--drive-mode" && i + 1 < argc)
      drive_mode = ParseDriveMode(argv[++i]);
    else if (a == "--speed-limit" && i + 1 < argc)
      speed_limit = std::strtof(argv[++i], nullptr);
    else if (a == "--stabilize")
      stabilize = true;
    else if (a == "--no-kids-accel-limit")
      kids_accel_limit = false;
    else if (a == "--no-kids-anti-spin")
      kids_anti_spin = false;
    else if (a == "--oversteer")
      oversteer = true;
    else if (a == "--oversteer-slip-thresh" && i + 1 < argc) {
      oversteer = true;
      oversteer_slip_thresh_deg = std::strtof(argv[++i], nullptr);
    } else if (a == "--oversteer-rate-thresh" && i + 1 < argc) {
      oversteer = true;
      oversteer_rate_thresh_deg_s = std::strtof(argv[++i], nullptr);
    } else if (a == "--oversteer-throttle-reduction" && i + 1 < argc) {
      oversteer = true;
      oversteer_throttle_reduction = std::strtof(argv[++i], nullptr);
    } else if (a == "--start-test" && i + 1 < argc) {
      start_test = true;
      test_params.type = ParseTestType(argv[++i]);
    } else if (a == "--target-accel" && i + 1 < argc)
      test_params.target_accel_g = std::strtof(argv[++i], nullptr);
    else if (a == "--test-duration" && i + 1 < argc) {
      test_params.duration_sec = std::strtof(argv[++i], nullptr);
      com_cruise_sec = test_params.duration_sec;
    } else if (a == "--test-steering" && i + 1 < argc) {
      test_params.steering = std::strtof(argv[++i], nullptr);
      com_steering = test_params.steering;
    } else if (a == "--pitch-comp")
      pitch_comp = true;
    else if (a == "--roll-comp" && i + 1 < argc)
      roll_comp_gain = std::strtof(argv[++i], nullptr);
    else if (a == "--slip-target-deg" && i + 1 < argc)
      slip_target_deg = std::strtof(argv[++i], nullptr);
    else if (a == "--kids-preset" && i + 1 < argc)
      kids_preset = ParseKidsPreset(argv[++i]);
    else if (a == "--madgwick-beta" && i + 1 < argc)
      madgwick_beta = std::strtof(argv[++i], nullptr);
    else if (a == "--lpf-cutoff-hz" && i + 1 < argc)
      lpf_cutoff_hz = std::strtof(argv[++i], nullptr);
    else if (a == "--com-offset" && i + 2 < argc) {
      const float rx = std::strtof(argv[++i], nullptr);
      const float ry = std::strtof(argv[++i], nullptr);
      com_offset = std::pair{rx, ry};
    } else if (a == "--start-com-calib" && i + 1 < argc)
      start_com_calib_at_ms =
          static_cast<uint32_t>(std::strtoul(argv[++i], nullptr, 10));
  }

  auto platform = std::make_unique<StdioPlatform>();
  StdioPlatform* p = platform.get();
  if (inverted_z_calib)
    p->SetInvertedZCalib(true);
  else
    p->SetIdentityCalib(identity_calib);
  p->SetMagCalib(mag_calib);
  p->SetLogToStderr(log_to_stderr);
  p->SetDriveMode(drive_mode);
  p->SetSpeedLimit(speed_limit);
  p->SetStabilize(stabilize);
  p->SetKidsAccelLimit(kids_accel_limit);
  p->SetKidsAntiSpin(kids_anti_spin);
  p->SetPitchComp(pitch_comp);
  if (roll_comp_gain) p->SetRollCompGain(*roll_comp_gain);
  if (slip_target_deg) p->SetSlipTargetDeg(*slip_target_deg);
  p->SetKidsPreset(kids_preset);
  if (madgwick_beta) p->SetMadgwickBeta(*madgwick_beta);
  if (lpf_cutoff_hz) p->SetLpfCutoffHz(*lpf_cutoff_hz);
  if (com_offset) p->SetComOffset(com_offset->first, com_offset->second);
  if (oversteer) {
    rc_vehicle::OversteerConfig cfg;
    cfg.warn_enabled = true;
    cfg.slip_thresh_deg = oversteer_slip_thresh_deg;
    cfg.rate_thresh_deg_s = oversteer_rate_thresh_deg_s;
    cfg.throttle_reduction = oversteer_throttle_reduction;
    cfg.Clamp();
    p->SetOversteerConfig(cfg);
  }

  VehicleControlUnified unified;
  unified.SetPlatform(std::move(platform));
  if (unified.Init() != rc_vehicle::PlatformError::Ok) {
    std::cerr << "sim_host: Init() failed\n";
    return 1;
  }

  // Авто-тест стартует перед первым тиком после калибровки IMU в покое: пока
  // она идёт, прошивка отклоняет авто-манёвры (LOS-380). Пульт в SIL
  // неактивен, поэтому дальше процедура получает тики сразу (аналог
  // start_test по WebSocket). Калибровка CoM стартует по логическому
  // времени, перед тиком: к этому моменту калибровка покоя уже должна
  // завершиться.
  auto step = [&](const InputFrame& f) {
    if (start_test && unified.GetCalibStage() != 1) {
      start_test = false;
      if (!unified.StartTest(test_params)) {
        std::cerr << "sim_host: StartTest() rejected\n";
        std::exit(1);
      }
    }
    if (start_com_calib_at_ms && p->GetTimeMs() >= *start_com_calib_at_ms) {
      start_com_calib_at_ms.reset();
      if (!unified.StartComOffsetCalibration(test_params.target_accel_g,
                                             com_steering, com_cruise_sec)) {
        std::cerr << "sim_host: StartComOffsetCalibration() rejected\n";
        std::exit(1);
      }
    }
    return StepAndFormat(unified, *p, f);
  };

  std::cout << OutputHeader() << '\n';

  std::string line;
  if (batch) {
    std::vector<InputFrame> frames;
    while (std::getline(std::cin, line)) {
      InputFrame f;
      if (ParseInputLine(line, f)) frames.push_back(f);
    }
    std::string out;
    for (const InputFrame& f : frames) {
      out += step(f);
      out += '\n';
    }
    std::cout << out;
    std::cout.flush();
  } else {
    std::cout.flush();
    while (std::getline(std::cin, line)) {
      InputFrame f;
      if (!ParseInputLine(line, f)) continue;
      std::cout << step(f) << '\n';
      std::cout.flush();
    }
  }
  return 0;
}
