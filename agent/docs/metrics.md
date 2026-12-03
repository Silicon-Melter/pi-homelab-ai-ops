# Metrics (VictoriaMetrics on A)

## What is scraped
Every 30s by VictoriaMetrics (`host/vm/scrape.yaml`). `instance` is the hostname: `raspberrypi` (A) or `retina-edge` (B).

| job | target | metrics |
|---|---|---|
| `node` | A `127.0.0.1:9100`, B `100.64.0.2:9100` (Tailscale) | `node_*`; A also `pi_*` (`host/pi_health.sh`, every minute); B also `retina_cam1_*` (probe) |
| `gatus` | `127.0.0.1:8080/metrics` | `gatus_results_*` |
| `victoriametrics` | `127.0.0.1:8428` | its own `vm_*` |

Labels: `role` is `host` (A) or `edge` (B) on `node`. Gatus labels are `key`, `group`, `name`, `type`; keys are `edge_ssh`, `edge_rtsp`, `edge_cam1`, `host_internet`.

## Limits
- Retention 30 days, 30s resolution. Data is on A's SD card (`host/data/vm`, git-ignored). Use `rate()` windows of 2m or more.
- API: `http://127.0.0.1:8428` only (loopback). Query timeout 30s, 64 MiB per query. The container is capped at 384 MB and 1 CPU.
- Find names: `/api/v1/label/__name__/values`; series of one metric: `/api/v1/series?match[]=retina_cam1_up`.

```
curl -s http://127.0.0.1:8428/api/v1/query --data-urlencode 'query=up == 0'
```

## Example PromQL
```
# Scrape or exporter down (1 = up)
up
# CPU busy % per instance
100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))
# Memory available (bytes, and %)
node_memory_MemAvailable_bytes
100 * node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes
# CPU temperature (deg C); also node_hwmon_temp_celsius{chip="thermal_thermal_zone0"} (two duplicate sensors)
node_thermal_zone_temp{type="cpu-thermal"}
# Root disk free %
100 * node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"}
# Camera feed as seen from B: 1 = ok; seconds since the last good probe (also retina_cam1_probe_duration_seconds)
retina_cam1_up
time() - retina_cam1_last_success_timestamp_seconds
# Gatus: 1 = success, 0 = failing (all endpoints, or one)
gatus_results_endpoint_success == 0
gatus_results_endpoint_success{key="edge_cam1"}
# A: SD card write rate, bytes per second (counter is 512-byte sectors)
rate(pi_sd_writes_sectors_total[1h]) * 512
# A: power and throttling (now / since boot); core volts is pi_core_volts
pi_undervoltage_now
pi_throttled_since_boot
# Textfile files: age in seconds (pi_health.prom should be under 120); 1 = collector error
time() - node_textfile_mtime_seconds
node_textfile_scrape_error
```
