#!/usr/bin/env bash
# Tests for host/pi_health.sh with a fake vcgencmd and a fake block-device stat file. Run: bash host/tests/test_pi_health.sh
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SCRIPT=$HERE/../pi_health.sh
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

fail=0
pass() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fail=1; }
# has FILE LINE: the exact line is in the file
has() { grep -qxF -- "$2" "$1" && pass "$3" || bad "$3 (wanted: $2)"; }
# lacks FILE PATTERN: no line starts with the pattern
lacks() { grep -q -- "^$2" "$1" && bad "$3 (found: $2)" || pass "$3"; }

# Fake vcgencmd: prints the values given in $FAKE_THROTTLED and $FAKE_VOLT (set per run).
cat >"$WORK/vcgencmd" <<'EOF'
#!/usr/bin/env bash
case "$1 ${2:-}" in
  "get_throttled ") echo "throttled=${FAKE_THROTTLED:-0x0}" ;;
  "measure_volts core") echo "volt=${FAKE_VOLT:-0.8563V}" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$WORK/vcgencmd"

# Fake /sys/block/mmcblk0/stat: field 7 (sectors written) is 7488836.
echo "   26481    15329  1718785    52678    24707    62416  7488836  2240483        0   174208  2300403      869       77 218813723     7241        0        0" >"$WORK/stat"

run() { # run OUT_DIR [env assignments...]
  local out=$1
  shift
  env VCGENCMD="$WORK/vcgencmd" SD_STAT="$WORK/stat" OUT_DIR="$out" "$@" bash "$SCRIPT"
}

# 1. 0x50005 = bits 0, 2, 16, 18: under-voltage and throttled, now and since boot.
out1=$WORK/out1
run "$out1" FAKE_THROTTLED=0x50005 FAKE_VOLT=0.8563V && pass "exit 0 with fake vcgencmd" || bad "exit 0 with fake vcgencmd"
f=$out1/pi_health.prom
has "$f" "pi_throttled_raw 327685" "raw 0x50005 = 327685"
has "$f" "pi_undervoltage_now 1" "undervoltage_now 1"
has "$f" "pi_throttled_now 1" "throttled_now 1"
has "$f" "pi_freq_capped_now 0" "freq_capped_now 0"
has "$f" "pi_soft_temp_limit_now 0" "soft_temp_limit_now 0"
has "$f" "pi_undervoltage_since_boot 1" "undervoltage_since_boot 1"
has "$f" "pi_throttled_since_boot 1" "throttled_since_boot 1"
has "$f" "pi_freq_capped_since_boot 0" "freq_capped_since_boot 0"
has "$f" "pi_soft_temp_limit_since_boot 0" "soft_temp_limit_since_boot 0"
has "$f" "pi_core_volts 0.8563" "core volts 0.8563"
has "$f" "pi_sd_writes_sectors_total 7488836" "SD writes counter = field 7"
for m in pi_throttled_raw pi_undervoltage_now pi_freq_capped_now pi_throttled_now pi_soft_temp_limit_now \
  pi_undervoltage_since_boot pi_freq_capped_since_boot pi_throttled_since_boot pi_soft_temp_limit_since_boot \
  pi_core_volts pi_sd_writes_sectors_total; do
  grep -q "^# HELP $m " "$f" && grep -q "^# TYPE $m " "$f" && pass "HELP/TYPE for $m" || bad "HELP/TYPE for $m"
done
grep -q '^# TYPE pi_sd_writes_sectors_total counter$' "$f" && pass "SD metric is a counter" || bad "SD metric is a counter"
[[ $(stat -c %a "$f") == 644 ]] && pass "file mode 644" || bad "file mode 644"
[[ -z $(ls -A "$out1" | grep -v '^pi_health.prom$') ]] && pass "no temp files left behind" || bad "no temp files left behind"

# 2. All eight bits set (0xF000F), then none (0x0).
out2=$WORK/out2
run "$out2" FAKE_THROTTLED=0xF000F >/dev/null
n=$(grep -cE '^pi_(undervoltage|freq_capped|throttled|soft_temp_limit)_(now|since_boot) 1$' "$out2/pi_health.prom")
[[ $n == 8 ]] && pass "0xF000F sets all 8 flags" || bad "0xF000F sets all 8 flags (got $n)"
out3=$WORK/out3
run "$out3" FAKE_THROTTLED=0x0 >/dev/null
n=$(grep -cE '^pi_(undervoltage|freq_capped|throttled|soft_temp_limit)_(now|since_boot) 0$' "$out3/pi_health.prom")
[[ $n == 8 ]] && pass "0x0 clears all 8 flags" || bad "0x0 clears all 8 flags (got $n)"
has "$out3/pi_health.prom" "pi_throttled_raw 0" "raw 0x0 = 0"

# 3. vcgencmd missing: the SD metric is still written, the vcgencmd ones are not.
out4=$WORK/out4
env VCGENCMD="$WORK/does-not-exist" SD_STAT="$WORK/stat" OUT_DIR="$out4" bash "$SCRIPT" && pass "exit 0 without vcgencmd" || bad "exit 0 without vcgencmd"
f=$out4/pi_health.prom
has "$f" "pi_sd_writes_sectors_total 7488836" "SD metric written without vcgencmd"
lacks "$f" "pi_throttled_raw" "no pi_throttled_raw without vcgencmd"
lacks "$f" "pi_core_volts" "no pi_core_volts without vcgencmd"

# 4. The file is replaced on every run (new counter value).
echo "1 2 3 4 5 6 7777 8" >"$WORK/stat"
run "$out1" FAKE_THROTTLED=0x0 >/dev/null
has "$out1/pi_health.prom" "pi_sd_writes_sectors_total 7777" "file is replaced on the next run"

if [[ $fail == 0 ]]; then echo "all passed"; else echo "SOME TESTS FAILED"; exit 1; fi
