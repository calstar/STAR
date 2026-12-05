# Compile the flight computer's portable sources into the ground station, from
# where they live (firmware/Flight_Computer/src), not from a copy: the rocket
# and the station must encode, check and modulate the same way. The list is
# the one tests/CMakeLists.txt links.
import os

Import("env")  # noqa: F821 (PlatformIO provides it)

FC = os.path.realpath(os.path.join(env.subst("$PROJECT_DIR"), "..", "Flight_Computer", "src"))  # noqa: F821
SHARED = [
    "app/usb_frame.c",
    "app/fc_config.c",
    "app/emmc_log.c",  # fc_config's CRC-32 (emmc_log_crc32)
    "app/flight_state.c",  # emmc_log's state names
    "app/status_report.c",
    "radio/frame.cpp",
    "chips/sx1262.cpp",
    "chips/sx1262_setup.cpp",
]

env.BuildSources(  # noqa: F821
    os.path.join("$BUILD_DIR", "flight_computer"),
    FC,
    src_filter=["-<*>"] + ["+<%s>" % s for s in SHARED],
)
