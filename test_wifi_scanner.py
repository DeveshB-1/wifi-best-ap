import subprocess
import unittest
from unittest import mock

import wifi_scanner as scanner


SAMPLE_NMCLI_WIFI = "\n".join(
    [
        r" :38\:17\:C3\:E2\:70\:03:GuestNet:1:130 Mbit/s:99:WPA2",
        r" :38\:17\:C3\:E2\:70\:00:PublicWiFi:1:130 Mbit/s:99:--",
        r" :38\:17\:C3\:E2\:70\:01:Office-Corp:1:130 Mbit/s:97:WPA2",
        r" :38\:17\:C3\:E2\:70\:11:Office-Corp:52:540 Mbit/s:89:WPA2",
        r" :38\:17\:C3\:E2\:71\:31:Office-Corp:100:540 Mbit/s:55:WPA2",
        r" :38\:17\:C3\:E2\:6D\:31:Office-Corp:36:260 Mbit/s:15:WPA2",
    ]
)


class TestWifiScanner(unittest.TestCase):
    def test_split_nmcli_terse_line_unescapes_bssid(self) -> None:
        line = r"*:38\:17\:C3\:E2\:70\:11:Office-Corp:52:540 Mbit/s:89:WPA2"
        parts = scanner.split_nmcli_terse_line(line)
        self.assertEqual(
            parts,
            ["*", "38:17:C3:E2:70:11", "Office-Corp", "52", "540 Mbit/s", "89", "WPA2"],
        )

    def test_scan_wifi_prefers_5ghz_low_congestion_ap(self) -> None:
        fake_proc = subprocess.CompletedProcess(
            args=["nmcli"], returncode=0, stdout=SAMPLE_NMCLI_WIFI, stderr=""
        )
        with mock.patch.object(scanner, "run_cmd", return_value=fake_proc):
            aps = scanner.scan_wifi(ssid="Office-Corp", rescan=False, min_signal=20)

        # 15% signal AP on ch 36 should be filtered out by min_signal=20
        self.assertEqual(len(aps), 3)
        # 5 GHz 540 Mbit/s AP on ch 52 should beat congested 2.4 GHz AP on ch 1
        self.assertEqual(aps[0].bssid, "38:17:C3:E2:70:11")
        self.assertEqual(aps[0].band, "5 GHz")
        self.assertGreater(aps[0].heuristic_score, aps[1].heuristic_score)

    def test_measure_ping_parses_rtt_and_loss(self) -> None:
        ping_out = (
            "PING 1.1.1.1 (1.1.1.1) 56(84) bytes of data.\n"
            "4 packets transmitted, 4 received, 0% packet loss, time 3004ms\n"
            "rtt min/avg/max/mdev = 11.200/14.525/18.100/2.400 ms\n"
        )
        fake_proc = subprocess.CompletedProcess(
            args=["ping"], returncode=0, stdout=ping_out, stderr=""
        )
        with mock.patch.object(scanner, "run_cmd", return_value=fake_proc):
            avg_ms, loss = scanner.measure_ping()
        self.assertEqual(avg_ms, 14.525)
        self.assertEqual(loss, 0.0)

    def test_measure_download_mbps(self) -> None:
        fake_proc = subprocess.CompletedProcess(
            args=["curl"], returncode=0, stdout="12500000.0 200", stderr=""
        )
        with mock.patch.object(scanner, "run_cmd", return_value=fake_proc):
            mbps = scanner.measure_download_mbps()
        self.assertEqual(mbps, 100.0)

    def test_benchmark_candidates_ranks_fastest_internet_first(self) -> None:
        ap1 = scanner.AccessPoint("AA:BB:CC:DD:EE:01", "Office-Corp", 52, 540, 89, "WPA2")
        ap2 = scanner.AccessPoint("AA:BB:CC:DD:EE:02", "Office-Corp", 100, 540, 75, "WPA2")

        with (
            mock.patch.object(scanner, "connect_to_bssid"),
            mock.patch.object(scanner.time, "sleep"),
            mock.patch.object(scanner, "measure_ping", side_effect=[(45.0, 0.0), (12.0, 0.0)]),
            mock.patch.object(scanner, "measure_download_mbps", side_effect=[25.0, 92.5]),
        ):
            results = scanner.benchmark_candidates(
                [ap1, ap2], profile="Office-Corp", device="wlan0", settle_seconds=0.0
            )

        self.assertEqual(results[0].ap.bssid, "AA:BB:CC:DD:EE:02")
        self.assertEqual(results[0].download_mbps, 92.5)
        self.assertTrue(results[0].connected)

    def test_main_defaults_to_benchmark_and_connects_to_fastest(self) -> None:
        ap1 = scanner.AccessPoint("AA:BB:CC:DD:EE:01", "Office-Corp", 52, 540, 89, "WPA2", heuristic_score=120.0)
        ap2 = scanner.AccessPoint("AA:BB:CC:DD:EE:02", "Office-Corp", 100, 540, 75, "WPA2", heuristic_score=105.0)
        bench_results = [
            scanner.BenchmarkResult(ap=ap2, connected=True, download_mbps=95.0, latency_ms=10.0, packet_loss_pct=0.0),
            scanner.BenchmarkResult(ap=ap1, connected=True, download_mbps=30.0, latency_ms=20.0, packet_loss_pct=0.0),
        ]

        with (
            mock.patch.object(scanner, "get_active_ssid", return_value="Office-Corp"),
            mock.patch.object(scanner, "scan_wifi", return_value=[ap1, ap2]),
            mock.patch.object(scanner, "get_wifi_device", return_value="wlan0"),
            mock.patch.object(scanner, "get_saved_profile_for_ssid", return_value="Office-Corp"),
            mock.patch.object(scanner, "benchmark_candidates", return_value=bench_results) as mock_bench,
            mock.patch.object(scanner, "connect_to_bssid") as mock_connect,
        ):
            rc = scanner.main([])

        self.assertEqual(rc, 0)
        mock_bench.assert_called_once()
        mock_connect.assert_called_once_with(
            ap2, profile="Office-Corp", device="wlan0", lock_bssid=True
        )


if __name__ == "__main__":
    unittest.main()
