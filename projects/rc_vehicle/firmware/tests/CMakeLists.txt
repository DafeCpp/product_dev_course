cmake_minimum_required(VERSION 3.16)
project(rc_vehicle_tests CXX)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Enable testing
enable_testing()

# Google Test
include(FetchContent)
FetchContent_Declare(
  googletest
  GIT_REPOSITORY https://github.com/google/googletest.git
  GIT_TAG v1.14.0
)
# For Windows: Prevent overriding the parent project's compiler/linker settings
set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(googletest)

FetchContent_Declare(
  cjson
  GIT_REPOSITORY https://github.com/DaveGamble/cJSON.git
  GIT_TAG v1.7.18
)
set(ENABLE_CJSON_TEST OFF CACHE BOOL "" FORCE)
set(ENABLE_CJSON_UTILS OFF CACHE BOOL "" FORCE)
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
# cJSON v1.7.18 declares cmake_minimum_required(VERSION 3.0); CMake >= 4 rejects
# that without a policy floor. Scoped to cJSON so googletest keeps its own.
set(CMAKE_POLICY_VERSION_MINIMUM 3.5)
FetchContent_MakeAvailable(cjson)
unset(CMAKE_POLICY_VERSION_MINIMUM)

include(GoogleTest)

# Common source files from the firmware
set(COMMON_DIR ${CMAKE_CURRENT_SOURCE_DIR}/../common)
include(${CMAKE_CURRENT_SOURCE_DIR}/../../../firmware_common/sources.cmake)

# Common sources that don't depend on platform
set(COMMON_SOURCES
    ${COMMON_DIR}/madgwick_filter.cpp
    ${COMMON_DIR}/failsafe.cpp
    ${COMMON_DIR}/lpf_butterworth.cpp
    ${COMMON_DIR}/imu_calibration.cpp
    ${COMMON_DIR}/control_components.cpp
    ${FIRMWARE_COMMON_SOURCES}
    ${COMMON_DIR}/vehicle_ekf.cpp
    ${COMMON_DIR}/vehicle_state_estimator.cpp
    ${COMMON_DIR}/drive_speed.cpp
    ${COMMON_DIR}/energy_meter.cpp
    ${COMMON_DIR}/drive_protection.cpp
    ${COMMON_DIR}/telemetry_log.cpp
    ${COMMON_DIR}/telemetry_event_log.cpp
    ${COMMON_DIR}/telemetry_config_snapshot.cpp
    ${COMMON_DIR}/motion_driver.cpp
    ${COMMON_DIR}/stabilization_config.cpp
    ${COMMON_DIR}/stabilization_pipeline.cpp
    ${COMMON_DIR}/kids_mode_processor.cpp
    ${COMMON_DIR}/self_test.cpp
    ${COMMON_DIR}/drive_modes.cpp
    ${COMMON_DIR}/drive_mode_registry.cpp
    ${COMMON_DIR}/calibration_manager.cpp
    ${COMMON_DIR}/stabilization_manager.cpp
    ${COMMON_DIR}/telemetry_manager.cpp
    ${COMMON_DIR}/vehicle_control_unified.cpp
    ${COMMON_DIR}/vehicle_control_unified_init.cpp
    ${COMMON_DIR}/steering_trim_calibration.cpp
    ${COMMON_DIR}/test_runner.cpp
    ${COMMON_DIR}/com_offset_calibration.cpp
    ${COMMON_DIR}/speed_calibration.cpp
    ${COMMON_DIR}/auto_drive_coordinator.cpp
    ${COMMON_DIR}/telemetry_builder.cpp
    ${COMMON_DIR}/diagnostics_reporter.cpp
    ${COMMON_DIR}/rc_link_monitor.cpp
    ${COMMON_DIR}/control_loop_helpers.cpp
    ${COMMON_DIR}/control_loop_processor.cpp
    ${COMMON_DIR}/mmc5983_spi.cpp
    ${COMMON_DIR}/mpu6050_spi.cpp
    ${COMMON_DIR}/mag_calibration.cpp
    ${COMMON_DIR}/tilt_estimator.cpp
    ${COMMON_DIR}/wheelspin_detector.cpp
    ${COMMON_DIR}/grip_loss_detector.cpp
    ${COMMON_DIR}/motor_config.cpp
    ${COMMON_DIR}/vesc_protocol.cpp
)

# Include directories
include_directories(
    ${COMMON_DIR}
    ${FIRMWARE_COMMON_INCLUDE_DIRS}
    ${CMAKE_CURRENT_SOURCE_DIR}/mocks
    ${CMAKE_CURRENT_SOURCE_DIR}/fixtures
    ${CMAKE_CURRENT_SOURCE_DIR}/sim
    ${cjson_SOURCE_DIR}
)

# Compiler flags
if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    add_compile_options(-Wall -Wextra -Wpedantic)
endif()

# Windows: define _USE_MATH_DEFINES so M_PI and friends are available
if(WIN32)
    add_compile_definitions(_USE_MATH_DEFINES)
endif()

# LOS-219: opt-in compile-check for the loop profiler (never built before).
option(RC_PROFILE_LOOP "Enable control_loop_processor per-stage profiling" OFF)
if(RC_PROFILE_LOOP)
    add_compile_definitions(RC_PROFILE_LOOP=1)
endif()

# Unit tests executable
add_executable(unit_tests
    ${COMMON_SOURCES}
    unit/test_madgwick.cpp
    unit/test_failsafe.cpp
    unit/test_lpf.cpp
    unit/test_pid.cpp
    unit/test_vehicle_ekf.cpp
    unit/test_vehicle_state_estimator.cpp
    unit/test_drive_speed.cpp
    unit/test_energy_meter.cpp
    unit/test_drive_protection.cpp
    ${COMMON_DIR}/drive_protection.cpp
    unit/test_tilt_estimator.cpp
    unit/test_wheelspin_detector.cpp
    unit/test_grip_loss_detector.cpp
    unit/test_telemetry_log.cpp
    unit/test_oversteer_guard.cpp
    unit/test_kids_mode.cpp
    unit/test_self_test.cpp
    unit/test_yaw_rate_controller.cpp
    unit/test_pitch_compensator.cpp
    unit/test_roll_compensator.cpp
    unit/test_slip_angle_controller.cpp
    unit/test_stabilization_pipeline.cpp
    unit/test_slew_rate.cpp
    unit/test_motor_config.cpp
    unit/test_vesc_protocol.cpp
    unit/test_control_source.cpp
    unit/test_rc_pulse_decoder.cpp
    unit/test_rc_link_monitor.cpp
    unit/test_telemetry_handler.cpp
    unit/test_diagnostics_reporter.cpp
    unit/test_drive_mode_registry.cpp
    unit/test_auto_drive_coordinator.cpp
    unit/test_drive_modes.cpp
    unit/test_telemetry_manager.cpp
    unit/test_telemetry_event_log.cpp
    unit/test_motion_driver.cpp
    unit/test_calibration_manager.cpp
    unit/test_stabilization_manager.cpp
    unit/test_steering_trim_calibration.cpp
    unit/test_test_runner.cpp
    unit/test_com_offset_calibration.cpp
    unit/test_speed_calibration.cpp
    unit/test_com_offset_correction.cpp
    unit/test_imu_calibration_forward.cpp
    unit/test_control_loop_helpers.cpp
    unit/test_control_loop_processor.cpp
    unit/test_imu_handler.cpp
    unit/test_mmc5983.cpp
    unit/test_mpu6050_spi.cpp
    unit/test_mag_calibration.cpp
    unit/test_stdio_platform.cpp
    unit/test_ws_command_registry.cpp
    # LOS-37: файл прошивки целиком; esp_http_server.h подменён mocks/.
    ${CMAKE_CURRENT_SOURCE_DIR}/../esp32_s3/main/ws_command_registry.cpp
    sim/stdio_platform.cpp
    integration/test_control_loop.cpp
)

target_link_libraries(unit_tests
    gtest
    gtest_main
    gmock
    cjson
)

# Discover tests
gtest_discover_tests(unit_tests)

# ─────────────────────────────────────────────────────────────────────────────
# sim_host — host-исполняемый файл прошивки для SIL-симуляции (FW-S2.1).
# Гоняет настоящий ControlLoopProcessor; сенсоры/выход через stdin/stdout.
# RC_TELEM_SEND_INTERVAL_MS=2 → телеметрия публикуется каждый тик (покадровый снапшот).
# ─────────────────────────────────────────────────────────────────────────────
add_executable(sim_host
    ${COMMON_SOURCES}
    sim/stdio_platform.cpp
    sim/sim_host_main.cpp
    sim/drive_speed_replay.cpp
    sim/energy_replay.cpp
    sim/protection_replay.cpp
)
target_link_libraries(sim_host cjson)
target_compile_definitions(sim_host PRIVATE RC_TELEM_SEND_INTERVAL_MS=2)

# Coverage support (optional)
option(ENABLE_COVERAGE "Enable coverage reporting" OFF)
if(ENABLE_COVERAGE)
    if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
        target_compile_options(unit_tests PRIVATE --coverage -O0 -g)
        target_link_options(unit_tests PRIVATE --coverage)

        find_program(LCOV_EXEC lcov)
        find_program(GENHTML_EXEC genhtml)

        if(LCOV_EXEC AND GENHTML_EXEC)
            add_custom_target(coverage
                COMMAND ${LCOV_EXEC} --directory . --zerocounters
                COMMAND $<TARGET_FILE:unit_tests>
                COMMAND ${LCOV_EXEC} --directory . --capture --output-file lcov.info --ignore-errors mismatch,inconsistent
                COMMAND ${LCOV_EXEC} --remove lcov.info
                    '/usr/*'
                    '*/_deps/*'
                    '*/tests/*'
                    --output-file lcov.info
                    --ignore-errors unused
                COMMAND ${GENHTML_EXEC} lcov.info --output-directory lcov-report
                COMMAND ${CMAKE_COMMAND} -E echo "Coverage report: ${CMAKE_BINARY_DIR}/lcov-report/index.html"
                WORKING_DIRECTORY ${CMAKE_BINARY_DIR}
                COMMENT "Generating firmware coverage report (lcov + genhtml)"
                DEPENDS unit_tests
            )
        else()
            message(WARNING "lcov/genhtml not found — `coverage` target unavailable. Install lcov to enable.")
        endif()
    endif()
endif()

# Print configuration
message(STATUS "RC Vehicle Tests Configuration:")
message(STATUS "  C++ Standard: ${CMAKE_CXX_STANDARD}")
message(STATUS "  Build Type: ${CMAKE_BUILD_TYPE}")
message(STATUS "  Coverage: ${ENABLE_COVERAGE}")
