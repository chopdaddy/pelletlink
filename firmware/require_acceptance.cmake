# Refuse to configure (and so to build or flash) until the user has accepted the
# project's risk and authorization terms: run  python3 tools/accept_risks.py
set(HARMANRF_TERMS_VERSION 1)   # keep in step with TERMS_VERSION in harmanrf/acceptance.py
if(DEFINED ENV{HOME})
    set(_harmanrf_home "$ENV{HOME}")
else()
    set(_harmanrf_home "$ENV{USERPROFILE}")
endif()
set(HARMANRF_ACK_FILE "${_harmanrf_home}/.config/harmanrf/risk-acknowledged")
set(_harmanrf_ok FALSE)
if(EXISTS "${HARMANRF_ACK_FILE}")
    file(STRINGS "${HARMANRF_ACK_FILE}" _harmanrf_lines REGEX "^terms_version=${HARMANRF_TERMS_VERSION}$")
    if(_harmanrf_lines)
        set(_harmanrf_ok TRUE)
    endif()
endif()
if(NOT _harmanrf_ok)
    message(FATAL_ERROR
        "\n  This firmware changes how a pellet stove operates and is experimental.\n"
        "  Before building or flashing it, read the disclaimer in README.md and accept\n"
        "  the risk and authorization terms by running, from the repository root:\n\n"
        "      python3 tools/accept_risks.py\n\n"
        "  (expected acknowledgement: ${HARMANRF_ACK_FILE}, terms v${HARMANRF_TERMS_VERSION})\n")
endif()
# Re-check whenever the acknowledgement file changes or disappears.
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${HARMANRF_ACK_FILE}")
