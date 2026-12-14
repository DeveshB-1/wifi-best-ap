#!/usr/bin/env python3
"""Wi-Fi Best AP Scanner & Fastest-Router Selector.

Scans all nearby access points (BSSIDs) for a target SSID (or the currently
connected SSID by default), scores them by band (5 GHz vs 2.4 GHz), PHY rate,
signal strength, and channel congestion, and benchmarks real internet speed &
latency across top candidates before connecting to the fastest router.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import subprocess
import sys
import time
from typing import Iterable, Sequence


DEFAULT_TEST_URL = "https://speed.cloudflare.com/__down?bytes=5000000"
DEFAULT_PING_HOST = "1.1.1.1"


@dataclasses.dataclass(frozen=True)
class AccessPoint:
    """Represents a single scanned Wi-Fi BSSID."""

    bssid: str
    ssid: str
    channel: int
    rate_mbps: int
    signal: int
    security: str
    in_use: bool = False
    congestion_count: int = 0
    heuristic_score: float = 0.0

    @property
    def band(self) -> str:
        if self.channel <= 14:
            return "2.4 GHz"
        return "5 GHz"


@dataclasses.dataclass(frozen=True)
class BenchmarkResult:
    """Measured network performance for a specific BSSID."""

    ap: AccessPoint
    connected: bool
    download_mbps: float
    latency_ms: float | None
    packet_loss_pct: float
    error: str | None = None

    @property
    def speed_score(self) -> float:
        if not self.connected or self.download_mbps <= 0:
            return -1.0
        latency_penalty = (self.latency_ms or 200.0) * 0.15
        loss_penalty = self.packet_loss_pct * 5.0
        return round(self.download_mbps - latency_penalty - loss_penalty, 2)


def run_cmd(
    args: Sequence[str],
    timeout: int = 15,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a system command and return its CompletedProcess."""
    proc = subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(args)}\n"
            f"{proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc


def split_nmcli_terse_line(line: str) -> list[str]:
    """Split a `nmcli -t` line on unescaped colons and unescape `\\:`."""
    parts = re.split(r"(?<!\\):", line)
    return [p.replace(r"\:", ":") for p in parts]


def parse_rate_mbps(rate_str: str) -> int:
    """Extract numeric Mbps from strings like '540 Mbit/s'."""
    match = re.search(r"(\d+)", rate_str)
    return int(match.group(1)) if match else 0


def count_channel_congestion(
    all_aps: Iterable[AccessPoint], target_channel: int
) -> int:
    """Count nearby APs sharing or overlapping the target channel."""
    count = 0
    for ap in all_aps:
        if target_channel <= 14 and ap.channel <= 14:
            if abs(ap.channel - target_channel) <= 2:
                count += 1
        elif ap.channel == target_channel:
            count += 1
    return max(0, count - 1)


def score_ap(ap: AccessPoint, congestion_count: int) -> float:
    """Compute a heuristic quality score favoring 5 GHz, high rate, strong signal, low congestion."""
    band_bonus = 35.0 if ap.channel > 14 else 0.0
    rate_score = min(ap.rate_mbps / 20.0, 60.0)
    signal_score = ap.signal * 0.85
    congestion_penalty = congestion_count * 4.5
    weak_signal_penalty = 25.0 if ap.signal < 35 else 0.0
    return round(
        band_bonus + rate_score + signal_score - congestion_penalty - weak_signal_penalty,
        2,
    )


def get_active_ssid() -> str | None:
    """Return the currently connected Wi-Fi SSID, if any."""
    proc = run_cmd(
        ["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi", "list"],
        timeout=10,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        parts = split_nmcli_terse_line(line)
        if len(parts) >= 2 and parts[0].strip().lower() == "yes" and parts[1].strip():
            return parts[1].strip()
    return None


def scan_wifi(
    ssid: str | None = None,
    rescan: bool = True,
    min_signal: int = 20,
    match_prefix: bool = False,
) -> list[AccessPoint]:
    """Scan Wi-Fi networks via nmcli and return scored APs matching `ssid` (or all if None)."""
    if rescan:
        # nmcli rescan can return non-zero if a scan is already underway; ignore errors.
        try:
            run_cmd(["nmcli", "device", "wifi", "rescan"], timeout=10)
            time.sleep(1.5)
        except subprocess.TimeoutExpired:
            pass

    proc = run_cmd(
        [
            "nmcli",
            "-t",
            "-f",
            "IN-USE,BSSID,SSID,CHAN,RATE,SIGNAL,SECURITY",
            "device",
            "wifi",
            "list",
        ],
        timeout=15,
        check=True,
    )

    all_aps: list[AccessPoint] = []
    for raw_line in proc.stdout.splitlines():
        if not raw_line.strip():
            continue
        fields = split_nmcli_terse_line(raw_line)
        if len(fields) < 7:
            continue
        in_use_s, bssid, ap_ssid, chan_s, rate_s, sig_s, security = fields[:7]
        if not bssid or not chan_s.isdigit() or not sig_s.isdigit():
            continue
        all_aps.append(
            AccessPoint(
                bssid=bssid.upper(),
                ssid=ap_ssid,
                channel=int(chan_s),
                rate_mbps=parse_rate_mbps(rate_s),
                signal=int(sig_s),
                security=security,
                in_use=(in_use_s.strip() == "*"),
            )
        )

    target_lower = ssid.lower() if ssid else None
    matched: list[AccessPoint] = []
    for ap in all_aps:
        if not ap.ssid:
            continue
        if target_lower is not None:
            ap_lower = ap.ssid.lower()
            is_match = (
                ap_lower.startswith(target_lower)
                if match_prefix
                else ap_lower == target_lower
            )
            if not is_match:
                continue
        if ap.signal < min_signal:
            continue
        congestion = count_channel_congestion(all_aps, ap.channel)
        matched.append(
            dataclasses.replace(
                ap,
                congestion_count=congestion,
                heuristic_score=score_ap(ap, congestion),
            )
        )

    matched.sort(key=lambda a: (a.heuristic_score, a.signal, a.rate_mbps), reverse=True)
    return matched


def get_wifi_device() -> str:
    """Return the active Wi-Fi interface name (e.g., wlan0)."""
    proc = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"], check=True)
    for line in proc.stdout.splitlines():
        parts = split_nmcli_terse_line(line)
        if len(parts) >= 2 and parts[1] == "wifi":
            return parts[0]
    raise RuntimeError("No Wi-Fi device found via nmcli.")


def get_saved_profile_for_ssid(ssid: str) -> str | None:
    """Return the saved NetworkManager connection name matching `ssid`, if any."""
    proc = run_cmd(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"], check=True)
    for line in proc.stdout.splitlines():
        parts = split_nmcli_terse_line(line)
        if len(parts) >= 2 and parts[1] in ("wifi", "802-11-wireless") and parts[0] == ssid:
            return parts[0]
    return None


def set_profile_bssid(profile: str, bssid: str | None) -> None:
    """Pin or unpin a NetworkManager Wi-Fi profile to a specific BSSID."""
    value = bssid if bssid else ""
    run_cmd(
        ["nmcli", "connection", "modify", profile, "802-11-wireless.bssid", value],
        check=True,
    )


def connect_to_bssid(
    ap: AccessPoint,
    profile: str | None,
    device: str,
    lock_bssid: bool = True,
) -> None:
    """Connect to a specific AP BSSID using an existing profile or direct connect."""
    if profile:
        set_profile_bssid(profile, ap.bssid)
        run_cmd(["nmcli", "connection", "up", profile, "ifname", device], timeout=25, check=True)
        if not lock_bssid:
            set_profile_bssid(profile, None)
    else:
        run_cmd(
            ["nmcli", "device", "wifi", "connect", ap.bssid, "ifname", device],
            timeout=25,
            check=True,
        )


def measure_ping(host: str = DEFAULT_PING_HOST, count: int = 4) -> tuple[float | None, float]:
    """Return (avg_latency_ms, packet_loss_pct)."""
    proc = run_cmd(["ping", "-c", str(count), "-W", "2", host], timeout=15)
    loss_match = re.search(r"(\d+(?:\.\d+)?)%\s+packet loss", proc.stdout)
    loss_pct = float(loss_match.group(1)) if loss_match else 100.0
    rtt_match = re.search(
        r"=\s*[\d.]+/([\d.]+)/[\d.]+/[\d.]+\s*ms", proc.stdout
    )
    avg_ms = float(rtt_match.group(1)) if rtt_match else None
    return avg_ms, loss_pct


def measure_download_mbps(url: str = DEFAULT_TEST_URL, max_time: int = 10) -> float:
    """Measure HTTP download throughput in Mbps using curl."""
    proc = run_cmd(
        [
            "curl",
            "-sS",
            "-L",
            "-o",
            "/dev/null",
            "-w",
            "%{speed_download} %{http_code}",
            "--max-time",
            str(max_time),
            url,
        ],
        timeout=max_time + 5,
        check=True,
    )
    parts = proc.stdout.strip().split()
    if len(parts) < 2:
        raise RuntimeError(f"Unexpected curl output: {proc.stdout!r}")
    bytes_per_sec = float(parts[0])
    http_code = int(parts[1])
    if http_code < 200 or http_code >= 400:
        raise RuntimeError(f"Speed test endpoint returned HTTP {http_code}")
    return round((bytes_per_sec * 8.0) / 1_000_000.0, 2)


def benchmark_candidates(
    candidates: Sequence[AccessPoint],
    profile: str | None,
    device: str,
    test_url: str = DEFAULT_TEST_URL,
    ping_host: str = DEFAULT_PING_HOST,
    settle_seconds: float = 2.0,
) -> list[BenchmarkResult]:
    """Connect to each candidate BSSID and measure real latency + download speed."""
    results: list[BenchmarkResult] = []
    for ap in candidates:
        print(
            f"Testing {ap.bssid} ({ap.ssid}, {ap.band}, ch {ap.channel}, "
            f"{ap.signal}% signal, {ap.rate_mbps} Mbit/s)...",
            flush=True,
        )
        try:
            ap_profile = profile or get_saved_profile_for_ssid(ap.ssid)
            connect_to_bssid(ap, profile=ap_profile, device=device, lock_bssid=True)
            time.sleep(settle_seconds)
            latency_ms, loss_pct = measure_ping(ping_host)
            dl_mbps = measure_download_mbps(test_url)
            results.append(
                BenchmarkResult(
                    ap=ap,
                    connected=True,
                    download_mbps=dl_mbps,
                    latency_ms=latency_ms,
                    packet_loss_pct=loss_pct,
                )
            )
        except Exception as exc:  # noqa: BLE001
            results.append(
                BenchmarkResult(
                    ap=ap,
                    connected=False,
                    download_mbps=0.0,
                    latency_ms=None,
                    packet_loss_pct=100.0,
                    error=str(exc),
                )
            )

    results.sort(key=lambda r: r.speed_score, reverse=True)
    return results


def format_scan_table(aps: Sequence[AccessPoint]) -> str:
    """Format scanned APs as a readable terminal table."""
    if not aps:
        return "No matching access points found."
    header = (
        f"{'USE':<4} {'BSSID':<18} {'SSID':<18} {'BAND':<8} "
        f"{'CH':>3} {'RATE':>9} {'SIG':>4} {'CONG':>4} {'SCORE':>6}"
    )
    lines = [header, "-" * len(header)]
    for ap in aps:
        use_mark = "*" if ap.in_use else ""
        lines.append(
            f"{use_mark:<4} {ap.bssid:<18} {ap.ssid[:18]:<18} {ap.band:<8} "
            f"{ap.channel:>3} {ap.rate_mbps:>4} Mbps {ap.signal:>3}% "
            f"{ap.congestion_count:>4} {ap.heuristic_score:>6.1f}"
        )
    return "\n".join(lines)


def format_benchmark_table(results: Sequence[BenchmarkResult]) -> str:
    """Format active benchmark results as a readable terminal table."""
    header = (
        f"{'BSSID':<18} {'BAND':<8} {'CH':>3} {'SIG':>4} "
        f"{'DOWN Mbps':>10} {'PING ms':>8} {'LOSS':>6} {'SCORE':>7}  STATUS"
    )
    lines = [header, "-" * len(header)]
    for res in results:
        ping_s = f"{res.latency_ms:.1f}" if res.latency_ms is not None else "-"
        status = "OK" if res.connected else f"ERR: {res.error}"
        lines.append(
            f"{res.ap.bssid:<18} {res.ap.band:<8} {res.ap.channel:>3} "
            f"{res.ap.signal:>3}% {res.download_mbps:>10.2f} {ping_s:>8} "
            f"{res.packet_loss_pct:>5.1f}% {res.speed_score:>7.2f}  {status}"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scan multi-AP Wi-Fi routers, benchmark internet speed, and connect to the fastest AP."
    )
    parser.add_argument(
        "--ssid",
        default=None,
        help="Target SSID to scan (defaults to the currently active Wi-Fi SSID, or all visible SSIDs if disconnected).",
    )
    parser.add_argument(
        "--match-prefix",
        action="store_true",
        help="Match SSIDs starting with --ssid instead of exact match.",
    )
    parser.add_argument(
        "--no-rescan",
        action="store_true",
        help="Use cached nmcli scan list instead of triggering a fresh Wi-Fi rescan.",
    )
    parser.add_argument(
        "--min-signal",
        type=int,
        default=20,
        help="Minimum signal percentage (0-100) to consider (default: 20).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--scan",
        action="store_true",
        help="Scan and rank routers without changing the current connection.",
    )
    mode.add_argument(
        "--connect",
        action="store_true",
        help="Connect immediately to the top heuristically scored router.",
    )
    mode.add_argument(
        "--benchmark",
        action="store_true",
        help="Benchmark top N routers with live ping & HTTP speed test, then connect to the fastest (default).",
    )
    mode.add_argument(
        "--unlock",
        action="store_true",
        help="Clear any BSSID lock on the saved NetworkManager profile so normal roaming resumes.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=3,
        help="Number of top candidate routers to speed-test in --benchmark mode (default: 3).",
    )
    parser.add_argument(
        "--no-lock",
        action="store_true",
        help="Do not pin the NetworkManager profile to the winning BSSID after connecting.",
    )
    parser.add_argument(
        "--test-url",
        default=DEFAULT_TEST_URL,
        help="HTTP URL for download speed test in --benchmark mode.",
    )
    parser.add_argument(
        "--ping-host",
        default=DEFAULT_PING_HOST,
        help=f"Host to ping for latency test (default: {DEFAULT_PING_HOST}).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    target_ssid = args.ssid if args.ssid is not None else get_active_ssid()

    if args.unlock:
        if not target_ssid:
            print("Specify --ssid <name> (or connect to Wi-Fi) to unlock a profile.", file=sys.stderr)
            return 1
        profile = get_saved_profile_for_ssid(target_ssid)
        if not profile:
            print(f"No saved NetworkManager profile found for '{target_ssid}'.", file=sys.stderr)
            return 1
        set_profile_bssid(profile, None)
        print(f"Cleared BSSID lock on profile '{profile}'.")
        return 0

    aps = scan_wifi(
        ssid=target_ssid,
        rescan=not args.no_rescan,
        min_signal=args.min_signal,
        match_prefix=args.match_prefix,
    )
    print(format_scan_table(aps))
    if not aps:
        return 1

    best_heuristic = aps[0]
    if args.scan:
        print(
            f"\nRecommended AP: {best_heuristic.bssid} "
            f"({best_heuristic.ssid}, {best_heuristic.band}, ch {best_heuristic.channel}, "
            f"{best_heuristic.signal}% signal, score {best_heuristic.heuristic_score})"
        )
        print("Run without --scan (or with --connect / --benchmark) to switch to the best router.")
        return 0

    device = get_wifi_device()
    profile = get_saved_profile_for_ssid(best_heuristic.ssid) if target_ssid else None
    lock_bssid = not args.no_lock

    if args.connect:
        ap_profile = profile or get_saved_profile_for_ssid(best_heuristic.ssid)
        print(f"\nConnecting to best heuristic AP {best_heuristic.bssid} ({best_heuristic.ssid}) on {device}...")
        connect_to_bssid(best_heuristic, profile=ap_profile, device=device, lock_bssid=lock_bssid)
        print(f"Connected to {best_heuristic.bssid} ({best_heuristic.band}, ch {best_heuristic.channel}).")
        return 0

    candidates = aps[: max(1, args.top)]
    print(f"\nBenchmarking top {len(candidates)} candidate(s) on {device}...\n")
    results = benchmark_candidates(
        candidates,
        profile=profile,
        device=device,
        test_url=args.test_url,
        ping_host=args.ping_host,
    )
    print("\n" + format_benchmark_table(results))

    winners = [r for r in results if r.connected and r.download_mbps > 0]
    if not winners:
        print("\nAll benchmark candidates failed.", file=sys.stderr)
        return 2

    winner = winners[0]
    ping_str = f"{winner.latency_ms:.1f} ms ping" if winner.latency_ms is not None else "ping n/a"
    print(
        f"\nFastest router: {winner.ap.bssid} ({winner.ap.ssid}, "
        f"{winner.download_mbps:.2f} Mbps, {ping_str}). Connecting..."
    )
    winner_profile = profile or get_saved_profile_for_ssid(winner.ap.ssid)
    connect_to_bssid(winner.ap, profile=winner_profile, device=device, lock_bssid=lock_bssid)
    print(f"Connected to fastest router {winner.ap.bssid}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
