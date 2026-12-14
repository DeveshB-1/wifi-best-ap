# wifi-best-ap

A zero-dependency Linux CLI tool for multi-AP Wi-Fi networks (offices, campuses, mesh setups) that scans all nearby BSSIDs for an SSID, ranks them by **5 GHz vs 2.4 GHz band**, **PHY link rate**, **signal strength**, and **channel congestion**, and benchmarks real internet speed & latency across top candidates before connecting to the fastest access point.

## Requirements

- Linux with NetworkManager (`nmcli`)
- Python 3.10+
- `ping` and `curl` (for live speed/latency benchmarking)

## Usage

```bash
# 1. Benchmark top 3 APs for your current Wi-Fi SSID and connect to the fastest (default)
python3 wifi_scanner.py

# 2. Target a specific SSID
python3 wifi_scanner.py --ssid "Office-Corp"

# 3. Read-only scan & rank table (does not change your Wi-Fi connection)
python3 wifi_scanner.py --scan

# 4. Connect immediately to the best heuristically scored AP (skip speed test)
python3 wifi_scanner.py --connect

# 5. Clear BSSID pinning on the NetworkManager profile to re-enable normal roaming
python3 wifi_scanner.py --unlock --ssid "Office-Corp"
```

## Options

| Flag | Description |
| --- | --- |
| `--ssid <name>` | Target SSID (defaults to your currently active Wi-Fi SSID, or all visible SSIDs if disconnected) |
| `--match-prefix` | Match all SSIDs starting with `--ssid` |
| `--top <N>` | Number of top candidate BSSIDs to speed-test (default: `3`) |
| `--min-signal <pct>` | Ignore APs below this signal percentage (default: `20`) |
| `--no-lock` | Connect without pinning `802-11-wireless.bssid` on the NetworkManager profile |
| `--no-rescan` | Skip triggering a fresh `nmcli device wifi rescan` |
| `--test-url <url>` | Custom HTTP URL for download speed testing |
| `--ping-host <host>` | Host to ping for latency measurement (default: `1.1.1.1`) |

## License

MIT
