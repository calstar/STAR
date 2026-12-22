cmake_minimum_required(VERSION 3.16)
project(star_app LANGUAGES C)

# Host tests for the portable task cores in app/ (no HAL, no RTOS): the same
# step functions the RTOS tasks call, driven by a virtual clock and fake chips.
enable_testing()
option(SELF_TEST_SANITIZERS "Run host tests with address/undefined sanitizers" OFF)

set(ROOT ${CMAKE_CURRENT_SOURCE_DIR}/../..)
set(FAKES ${ROOT}/tests/fakes)

add_library(star_app STATIC
    ${ROOT}/src/app/sensors_core.c
    ${ROOT}/src/app/flight_detect.c
    ${ROOT}/src/app/gnss_core.c
    ${ROOT}/src/app/battery.c
    ${ROOT}/src/app/boot_report.c
    ${ROOT}/src/app/sleep_math.c
    ${ROOT}/src/app/mode_core.c
    ${ROOT}/src/app/flight_state.c
    ${ROOT}/src/app/led_show.c
    ${ROOT}/src/app/fc_config.c
    ${ROOT}/src/app/status_report.c
    ${ROOT}/src/app/emmc_log.c
    ${ROOT}/src/app/backup_thin.c
    ${ROOT}/src/chips/ubx.c
    ${ROOT}/src/chips/gnss_frame.c
    ${FAKES}/fake_gnss.c
    ${ROOT}/src/chips/dev_ism330dhcx.c
    ${ROOT}/src/chips/dev_h3lis100dl.c
    ${ROOT}/src/chips/dev_ms5611.c
    ${FAKES}/fake_regs.c
    ${FAKES}/fake_baro.c)
target_link_libraries(star_app PUBLIC m)
target_include_directories(star_app PUBLIC ${ROOT}/src/app ${ROOT}/src/chips ${ROOT}/src/radio ${FAKES})

set(TESTS test_sensors_core test_flight_detect test_gnss_core test_boot_report test_sleep_math test_mode_core test_fc_config test_status_report test_led_show test_backup_thin)
foreach(t ${TESTS})
    add_executable(${t} ${t}.c)
    target_link_libraries(${t} PRIVATE star_app)
    add_test(NAME ${t} COMMAND ${t})
endforeach()

# board_exti.c (the IMU's edge ring, in its ISR) against fake main.h and
# CMSIS: the fakes come first, so the real HAL headers are never seen.
add_executable(test_board_exti test_board_exti.c ${ROOT}/src/board/board_exti.c)
target_include_directories(test_board_exti BEFORE PRIVATE exti_fakes)
target_include_directories(test_board_exti PRIVATE ${ROOT}/src/board)
add_test(NAME test_board_exti COMMAND test_board_exti)

foreach(target star_app ${TESTS} test_board_exti)
    set_target_properties(${target} PROPERTIES C_STANDARD 11 C_EXTENSIONS OFF)
    target_compile_options(${target} PRIVATE -Wall -Wextra -Wpedantic -Werror)
    if(SELF_TEST_SANITIZERS)
        target_compile_options(${target} PRIVATE -fsanitize=address,undefined -fno-omit-frame-pointer)
        target_link_options(${target} PRIVATE -fsanitize=address,undefined)
    endif()
endforeach()
