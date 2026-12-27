#!/bin/zsh
# One-command parallel verification gate for Move & Copy.
# Usage: zsh tests/verify.sh [--build] [--card]
set -eu

ROOT="${0:a:h:h}"
cd "$ROOT"

DO_BUILD=0
DO_CARD=0
for arg in "$@"; do
    case "$arg" in
        --build) DO_BUILD=1 ;;
        --card) DO_CARD=1 ;;
        *) echo "Unknown flag: $arg" >&2; exit 2 ;;
    esac
done

LOGS=$(mktemp -d)
trap 'rm -rf "$LOGS"' EXIT

if (( DO_BUILD )); then
    t0=$(date +%s)
    rm -rf "$ROOT/Move & Copy.app"
    echo "[build] Building Move & Copy.app..."
    if ! zsh "$ROOT/src/build.sh" >"$LOGS/build.log" 2>&1; then
        cat "$LOGS/build.log"
        echo "[build] FAIL"
        exit 1
    fi
    if grep -E "warning:" "$LOGS/build.log" | grep -v "install_name_tool: warning:"; then
        echo "[build] FAIL: unexpected compiler warnings"
        exit 1
    fi
    echo "[build] PASS ($(( $(date +%s) - t0 ))s, 0 Swift warnings)"
fi

typeset -a PIDS
typeset -a NAMES

launch_lane() {
    local name=$1
    shift
    local log="$LOGS/$name.log"
    (
        t0=$(date +%s)
        if "$@" >"$log" 2>&1; then
            echo "PASS $(( $(date +%s) - t0 ))" >"$LOGS/$name.status"
        else
            echo "FAIL $(( $(date +%s) - t0 ))" >"$LOGS/$name.status"
        fi
    ) &
    PIDS+=($!)
    NAMES+=("$name")
}

launch_lane runtime zsh "$ROOT/tests/runtime.sh"
launch_lane run python3 -B "$ROOT/tests/run.py"
launch_lane gui_visual zsh -c "python3 -B '$ROOT/tests/gui.py' && python3 -B '$ROOT/tests/visual_audit.py' '$ROOT/tests/snapshots/post'"
if (( DO_CARD )); then
    launch_lane card python3 -B "$ROOT/tests/card.py"
fi

FAILED=0
for (( i = 1; i <= ${#NAMES}; i++ )); do
    name="${NAMES[$i]}"
    pid="${PIDS[$i]}"
    wait "$pid" || true
    read -r st secs <"$LOGS/$name.status"
    printf "[%-10s] %s (%ss)\n" "$name" "$st" "$secs"
    if [[ "$st" != "PASS" ]]; then
        FAILED=1
        echo "--- $name log ---"
        cat "$LOGS/$name.log"
    fi
done

if (( FAILED )); then
    exit 1
fi
echo "ALL VERIFICATION LANES PASSED."
