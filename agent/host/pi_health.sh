#!/usr/bin/env bash
# Pi A health metrics for node_exporter's textfile collector: writes metrics/pi_health.prom atomically.
# Run by pi_health.timer (systemd user unit) every minute.
#   throttled bits (vcgencmd get_throttled): 0 under-voltage, 1 arm frequency capped, 2 throttled, 3 soft temperature limit
#   (now); bits 16-19 are the same four conditions "has occurred since boot".
#   SD card writes: field 7 of /sys/block/mmcblk0/stat is the number of 512-byte sectors written since boot.
# Env overrides (used by the tests): VCGENCMD (binary), OUT_DIR (default: metrics/ next to this script), SD_STAT.
# If vcgencmd is missing or fails, its metrics are left out and the SD metric is still written.
set -u

VCGENCMD=${VCGENCMD:-vcgencmd}
SD_STAT=${SD_STAT:-/sys/block/mmcblk0/stat}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
OUT_DIR=${OUT_DIR:-$HERE/metrics}
OUT=$OUT_DIR/pi_health.prom

mkdir -p "$OUT_DIR" || exit 1
# The temp name does not end in .prom, so the textfile collector never reads a half-written file.
tmp=$(mktemp "$OUT_DIR/.pi_health.prom.XXXXXX") || exit 1
trap 'rm -f "$tmp"' EXIT

n=0
# emit NAME TYPE HELP VALUE
emit() {
  printf '# HELP %s %s\n# TYPE %s %s\n%s %s\n' "$1" "$3" "$1" "$2" "$1" "$4" >>"$tmp"
  n=$((n + 1))
}

if command -v "$VCGENCMD" >/dev/null 2>&1; then
  if raw=$("$VCGENCMD" get_throttled 2>/dev/null) && [[ $raw =~ ^throttled=(0x[0-9a-fA-F]+)$ ]]; then
    t=$((BASH_REMATCH[1]))
    emit pi_throttled_raw gauge "Raw bitmask of vcgencmd get_throttled." "$t"
    emit pi_undervoltage_now gauge "1 if the supply voltage is below the minimum right now (bit 0)." $(((t >> 0) & 1))
    emit pi_freq_capped_now gauge "1 if the ARM frequency is capped right now (bit 1)." $(((t >> 1) & 1))
    emit pi_throttled_now gauge "1 if the CPU is throttled right now (bit 2)." $(((t >> 2) & 1))
    emit pi_soft_temp_limit_now gauge "1 if the soft temperature limit is active right now (bit 3)." $(((t >> 3) & 1))
    emit pi_undervoltage_since_boot gauge "1 if under-voltage has occurred since boot (bit 16)." $(((t >> 16) & 1))
    emit pi_freq_capped_since_boot gauge "1 if the ARM frequency has been capped since boot (bit 17)." $(((t >> 17) & 1))
    emit pi_throttled_since_boot gauge "1 if throttling has occurred since boot (bit 18)." $(((t >> 18) & 1))
    emit pi_soft_temp_limit_since_boot gauge "1 if the soft temperature limit has been active since boot (bit 19)." $(((t >> 19) & 1))
  fi
  if v=$("$VCGENCMD" measure_volts core 2>/dev/null) && [[ $v =~ ^volt=([0-9]+(\.[0-9]+)?)V$ ]]; then
    emit pi_core_volts gauge "Core voltage in volts (vcgencmd measure_volts core)." "${BASH_REMATCH[1]}"
  fi
fi

if [[ -r $SD_STAT ]] && read -r -a f <"$SD_STAT" && [[ ${f[6]:-} =~ ^[0-9]+$ ]]; then
  emit pi_sd_writes_sectors_total counter "512-byte sectors written to the SD card since boot (field 7 of the block device stat file)." "${f[6]}"
fi

chmod 644 "$tmp"
mv -f "$tmp" "$OUT" || exit 1
trap - EXIT
# Nothing collected at all: the (empty) file still replaces the old one so stale values do not linger, but report failure.
[[ $n -gt 0 ]]
