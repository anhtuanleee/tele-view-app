import base64
import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import manager as m

IP = "8.8.8.8"
RAW = b"""client
dev tun
proto udp
remote 8.8.8.8 1194
cipher AES-128-CBC
auth SHA1
<ca>
-----BEGIN CERTIFICATE-----
YWJj
-----END CERTIFICATE-----
</ca>
"""
# Synthetic PEM only tests syntax. Real OpenVPN verifies actual certificates.
def catalog(country="VN", raw=RAW, ip=IP):
    f = io.StringIO()
    f.write("*vpn_servers\n")
    w = csv.writer(f)
    w.writerow(["#IP", "CountryShort", "Score", "Uptime", "OpenVPN_ConfigData_Base64"])
    w.writerow([ip, country, "20", "10000", base64.b64encode(raw).decode()])
    f.write("*\n")
    return f.getvalue().encode()


class ParserTests(unittest.TestCase):
    def test_generated_strict_config(self):
        endpoint, config = m.sanitize(RAW, IP)
        self.assertEqual(endpoint, "8.8.8.8:1194/udp")
        self.assertIn(b"remote-cert-tls server", config)
        self.assertIn(b"tls-version-min 1.2", config)
        self.assertIn(b"data-ciphers-fallback AES-128-CBC", config)

    def test_gluetun_protocol_aliases(self):
        for source, expected in m.PROTOS.items():
            with self.subTest(source=source):
                raw = RAW.replace(b"proto udp", ("proto " + source).encode())
                endpoint, config = m.sanitize(raw, IP)
                self.assertIn(expected, {"udp", "tcp"})
                self.assertIn(("proto " + expected + "\n").encode(), config)
                self.assertTrue(endpoint.endswith("/" + expected))
                self.assertNotIn(b"proto tcp4-client", config)
                self.assertNotIn(b"proto udp4", config)
        raw = RAW.replace(b"proto udp\n", b"").replace(b"remote 8.8.8.8 1194",
                                                              b"remote 8.8.8.8 1194 tcp4-client")
        _, config = m.sanitize(raw, IP)
        self.assertIn(b"proto tcp\n", config)

    def test_no_untrusted_directives(self):
        for extra in (b"up /bin/sh", b"plugin foo", b"script-security 3", b"remote 1.1.1.1 443",
                      b"<connection>", b"ca /etc/shadow", b"management 0.0.0.0 8080"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                m.sanitize(RAW + extra + b"\n", IP)

    def test_does_not_forward_ignored_arguments(self):
        _, config = m.sanitize(RAW + b"auth-user-pass /etc/shadow\nremote-cert-tls client\n", IP)
        self.assertNotIn(b"/etc/shadow", config)
        self.assertNotIn(b"remote-cert-tls client", config)

    def test_private_mismatch_malformed(self):
        for raw, ip in ((RAW, "1.1.1.1"), (RAW.replace(b"8.8.8.8", b"10.0.0.1"), "10.0.0.1"),
                        (RAW.replace(b"1194", b"65536"), IP),
                        (RAW.replace(b"YWJj", b"evil script"), IP)):
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                m.sanitize(raw, ip)

    def test_catalog_summary_distinguishes_empty_country_and_invalid(self):
        with self.assertLogs(m.log, level="INFO") as logs:
            m.candidates(catalog("JP"), "VN", set())
            m.candidates(catalog(raw=RAW + b"up /bin/sh\n"), "VN", set())
            m.candidates(catalog(), "VN", {IP})
        self.assertIn("matching=0 invalid=0 excluded=0 valid=0", logs.output[0])
        self.assertIn("matching=1 invalid=1 excluded=0 valid=0", logs.output[1])
        self.assertIn("matching=1 invalid=0 excluded=1 valid=0", logs.output[2])

    def test_catalog_country_and_exclusion(self):
        self.assertEqual(len(m.candidates(catalog(), "VN", set())), 1)
        self.assertEqual(m.candidates(catalog("JP"), "VN", set()), [])
        self.assertEqual(m.candidates(catalog(), "VN", {IP}), [])
        with self.assertRaises(ValueError):
            m.candidates(b"<html>", "VN", set())


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        directory = Path(self.tmp.name)
        self.config = directory / "custom.ovpn"
        self.original = RAW.replace(b"8.8.8.8", b"1.1.1.1")
        self.config.write_bytes(self.original)
        self.patch_config = patch.multiple(m, CONFIG=self.config, STATE=directory)
        self.patch_config.start()
        self.state = m.defaults()
        self.inspect = patch.object(m, "inspect", return_value=("id", "unhealthy")).start()
        self.fetch = patch.object(m, "fetch_catalog", return_value=catalog()).start()
        self.restart = patch.object(m, "restart_and_wait", return_value=True).start()

    def tearDown(self):
        patch.stopall()
        self.tmp.cleanup()

    def test_healthy_and_stopped_no_catalog(self):
        for status in ["healthy", "stopped", "starting"]:
            self.inspect.return_value = ("id", status)
            m.tick("gateway", "VN", self.state, 10000)
        self.fetch.assert_not_called()
        self.restart.assert_not_called()

    def test_three_failures_and_success(self):
        for now in (10000, 10060):
            m.tick("gateway", "VN", self.state, now)
        self.fetch.assert_not_called()
        m.tick("gateway", "VN", self.state, 10120)
        self.restart.assert_called_once()
        self.assertEqual(self.state["failures"], 0)
        self.assertEqual((m.STATE / "original.ovpn").read_bytes(), self.original)
        self.assertEqual((m.STATE / "last-good.ovpn").read_bytes(), self.config.read_bytes())

    def test_failed_attempt_cooldown(self):
        self.state["failures"] = 2
        self.restart.return_value = False
        m.tick("gateway", "VN", self.state, 10000)
        self.assertNotEqual(self.config.read_bytes(), self.original)
        m.tick("gateway", "VN", self.state, 10060)
        self.fetch.assert_called_once()
        self.restart.assert_called_once()

    def test_no_change_if_health_recovers(self):
        self.state["failures"] = 2
        self.inspect.side_effect = [("id", "unhealthy"), ("id", "healthy")]
        m.tick("gateway", "VN", self.state, 10000)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.restart.assert_not_called()

    def test_rollback_previously_verified_config(self):
        self.state["failures"] = 2
        self.restart.return_value = False
        previous = m.sanitize(self.original, "1.1.1.1")[1]
        self.state["good"] = m.digest(previous)
        (m.STATE / "last-good.ovpn").write_bytes(previous)
        with patch.object(m, "secure_path"), patch.object(m, "docker") as docker:
            m.tick("gateway", "VN", self.state, 10000)
            docker.assert_called_once_with("restart", "--time", "10", "id", timeout=30)
        self.assertEqual(self.config.read_bytes(), previous)

    def test_no_candidate(self):
        self.state["failures"] = 2
        self.fetch.return_value = catalog("JP")
        m.tick("gateway", "VN", self.state, 10000)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.restart.assert_not_called()


if __name__ == "__main__":
    unittest.main()
