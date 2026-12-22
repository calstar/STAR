cmake_minimum_required(VERSION 3.16)
project(ground_station_tests LANGUAGES C CXX)

# The ground station's core on a laptop: the real USB, config, frame and
# SX1262-setup code from the flight computer, a fake radio and a fake board.
enable_testing()
option(GROUND_SANITIZERS "Run with address/undefined sanitizers" ON)
set(CMAKE_CXX_STANDARD 17)
set(ROOT ${CMAKE_CURRENT_SOURCE_DIR}/..)
set(FC ${ROOT}/../Flight_Computer/src)

add_executable(test_core
    test_core.cpp
    ${ROOT}/src/ground_core.cpp
    ${FC}/app/usb_frame.c
    ${FC}/app/fc_config.c
    ${FC}/app/emmc_log.c
    ${FC}/app/flight_state.c
    ${FC}/app/status_report.c
    ${FC}/radio/arm_gate.cpp  # what the rocket makes of what is sent
    ${FC}/radio/frame.cpp
    ${FC}/chips/sx1262_setup.cpp
    ${FC}/chips/sx1262.cpp)
target_include_directories(test_core PRIVATE ${ROOT}/src ${FC}/app ${FC}/radio ${FC}/chips)
target_compile_options(test_core PRIVATE -Wall -Wextra -Werror)
if(GROUND_SANITIZERS)
    target_compile_options(test_core PRIVATE -fsanitize=address,undefined -fno-sanitize-recover=all)
    target_link_options(test_core PRIVATE -fsanitize=address,undefined)
endif()
add_test(NAME test_core COMMAND test_core)
