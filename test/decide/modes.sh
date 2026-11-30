# modes.sh -- the suite's four pytest modes, the one list run_direct_matrix.sh and capture_suite_log.sh read.
#
# Sourced, never run. It keeps to bash 3.2, macOS's, so it uses no associative array.
#
#   mode_labels           prints the labels in order, comma-separated: auto,off,serializer,highs
#   mode_switch LABEL     prints the label's switch, an assignment (empty for auto); for an unknown label it prints
#                         one line to stderr and returns 2
#   mode_variables        prints the variable of each switch, one per line

# Each line: a label, then the one switch that makes a run that mode.
MODES='auto
off DECIDB_TEST_DIRECT_SOLVE=off
serializer DECIDB_VERIFY_SERIALIZER=1
highs DECIDB_FORCE_SOLVER=highs'

mode_labels() {
    local label switch labels=""
    while read -r label switch; do labels="${labels:+${labels},}${label}"; done <<< "${MODES}"
    echo "${labels}"
}

mode_switch() {
    local label switch
    while read -r label switch; do
        if [[ "${label}" == "$1" ]]; then
            echo "${switch}"
            return 0
        fi
    done <<< "${MODES}"
    echo "unknown mode '$1' -- expected one of $(mode_labels)" >&2
    return 2
}

mode_variables() {
    local label switch
    while read -r label switch; do
        if [[ -n "${switch}" ]]; then echo "${switch%%=*}"; fi
    done <<< "${MODES}"
}
