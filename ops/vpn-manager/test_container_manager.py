import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import container_manager as cm
from manager import digest, sanitize
from test_manager import RAW, catalog


class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        configdir = root / "config"
        state = root / "state"
        configdir.mkdir()
        state.mkdir()
        self.config = configdir / "custom.ovpn"
        self.seed = root / "seed.ovpn"
        self.seed.write_bytes(RAW.replace(b"8.8.8.8", b"1.1.1.1"))
        self.status = root / "status"
        self.state = cm.defaults()
        patch.multiple(cm, CONFIG=self.config, STATE=state, HEALTH=self.status,
                       SEED=self.seed).start()
        # Real root ownership guard is enforced on the deployed volumes; unit
        # tests may run as an unprivileged runner.
        patch.object(cm, "secure_path").start()
        self.fetch = patch.object(cm, "fetch_catalog", return_value=catalog()).start()
        self.web = patch.object(cm, "web_candidates", return_value=[]).start()
        patch.dict(os.environ, {"VPN_MANAGER_WEB_FALLBACK": "true"}).start()
        self.now = int(time.time())
        patch.object(cm.time, "time", return_value=self.now).start()
        cm.bootstrap()

    def tearDown(self):
        patch.stopall()
        self.tmp.cleanup()

    def marker(self, status, ts=None, hash_=None):
        self.status.write_text(f"{status} {hash_ or digest(self.config.read_bytes())} "
                               f"{self.now if ts is None else ts}\n")

    def empty_volume(self):
        self.config.unlink()
        self.seed.unlink()
        (cm.STATE / "original.ovpn").unlink()

    def test_auto_bootstrap_empty_volume_and_verify(self):
        self.empty_volume()
        self.assertFalse(cm.bootstrap(auto=True))
        self.assertFalse(self.config.exists())
        self.fetch.return_value = catalog("SG")
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now))
        _, expected = sanitize(RAW, "8.8.8.8")
        self.assertEqual(self.config.read_bytes(), expected)
        self.assertEqual(self.state["pending"], digest(expected))
        self.assertEqual(self.state["pending_country"], "SG")
        self.assertEqual(self.state["good"], "")
        self.assertFalse((cm.STATE / "original.ovpn").exists())
        self.marker("healthy")
        cm.tick("SG", self.state, self.now)
        self.assertEqual(self.state["good"], digest(expected))
        self.assertEqual(self.state["good_country"], "SG")
        self.assertTrue(cm.bootstrap(auto=True))
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now))
        self.fetch.assert_called_once()

    def test_auto_bootstrap_wrong_country_waits_and_retries(self):
        self.empty_volume()
        self.assertFalse(cm.bootstrap(auto=True))
        self.fetch.return_value = catalog("VN")
        self.assertFalse(cm.bootstrap_catalog("SG", self.state, self.now))
        self.assertFalse(self.config.exists())
        self.assertFalse(cm.bootstrap_catalog("SG", self.state, self.now + 30))
        self.fetch.assert_called_once()
        self.fetch.return_value = catalog("SG")
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now + cm.CATALOG_INTERVAL))
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.state["pending_country"], "SG")

    def test_auto_bootstrap_official_web_fallback(self):
        self.empty_volume()
        self.fetch.side_effect = OSError("catalog unavailable")
        self.web.return_value = [sanitize(RAW, "8.8.8.8")]
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now))
        self.assertEqual(self.web.call_args.args[0], "SG")
        self.assertEqual(self.state["pending_country"], "SG")

    def test_auto_bootstrap_rejects_unreachable_tcp(self):
        self.empty_volume()
        tcp = RAW.replace(b"proto udp", b"proto tcp")
        self.fetch.return_value = catalog("SG", raw=tcp)
        with patch.object(cm, "tcp_reachable", return_value=False):
            self.assertFalse(cm.bootstrap_catalog("SG", self.state, self.now))
        self.assertFalse(self.config.exists())
        self.assertTrue(self.state["probe_failures"])

    def test_auto_bootstrap_preserves_existing_config(self):
        data = self.config.read_bytes()
        self.seed.unlink()
        self.assertTrue(cm.bootstrap(auto=True))
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now))
        self.assertEqual(self.config.read_bytes(), data)
        self.fetch.assert_not_called()

    def test_manual_bootstrap_still_requires_seed(self):
        self.empty_volume()
        with self.assertRaises(FileNotFoundError):
            cm.bootstrap()

    def test_auto_bootstrap_preserves_config_created_during_lookup(self):
        data = self.config.read_bytes()
        self.empty_volume()
        def create_config():
            self.config.write_bytes(data)
            return catalog("SG")
        self.fetch.side_effect = create_config
        self.assertTrue(cm.bootstrap_catalog("SG", self.state, self.now))
        self.assertEqual(self.config.read_bytes(), data)
        self.assertEqual(self.state["pending"], "")

    def test_migrate_incompatible_pending_proto(self):
        for alias, normalized in ((b"tcp4-client", b"tcp"), (b"udp4", b"udp")):
            with self.subTest(alias=alias):
                _, good = sanitize(RAW.replace(b"proto udp", b"proto " + normalized), "8.8.8.8")
                old = good.replace(b"proto " + normalized + b"\n", b"proto " + alias + b"\n")
                self.config.write_bytes(old)
                self.state.update(pending=digest(old), pending_kind="candidate",
                                  pending_country="VN", last_attempt=self.now - 100,
                                  recent={"8.8.8.8": self.now - 100})
                cm.tick("VN", self.state, self.now)
                self.assertEqual(self.config.read_bytes(), good)
                self.assertEqual(self.state["pending"], digest(good))
                self.assertEqual(self.state["migration_from"], "")
                self.assertEqual(self.state["last_attempt"], self.now - 100)
                self.assertIn(b"remote-cert-tls server", good)
                self.marker("healthy")
                cm.tick("VN", self.state, self.now)
                self.assertEqual(self.state["good"], digest(good))
        self.fetch.assert_not_called()

    def test_resume_migration_after_interrupted_config_write(self):
        _, good = sanitize(RAW, "8.8.8.8")
        old = good.replace(b"proto udp\n", b"proto udp4\n")
        self.config.write_bytes(old)
        self.state.update(pending=digest(good), migration_from=digest(old),
                          pending_kind="candidate", pending_country="VN")
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), good)
        self.assertEqual(self.state["migration_from"], "")
        self.fetch.assert_not_called()

    def test_do_not_migrate_untracked_config(self):
        seed = self.config.read_bytes().replace(b"proto udp", b"proto tcp4-client")
        self.config.write_bytes(seed)
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), seed)
        self.fetch.assert_not_called()

    def test_seed_only_once(self):
        original = self.config.read_bytes()
        self.seed.write_bytes(b"changed host seed")
        cm.bootstrap()
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual((cm.STATE / "original.ovpn").read_bytes(), original)

    def test_stale_invalid_and_wrong_snapshot(self):
        for status, ts, hash_ in (("unhealthy", self.now - 31, None),
                                  ("unhealthy", self.now + 5, None),
                                  ("unhealthy", self.now, "a" * 64),
                                  ("bad", self.now, None)):
            self.marker(status, ts, hash_)
            self.state["failures"] = 2
            cm.tick("VN", self.state, self.now)
            self.assertEqual(self.state["failures"], 0)
        self.fetch.assert_not_called()

    def test_three_fresh_failures_and_success(self):
        original = self.config.read_bytes()
        self.marker("unhealthy")
        cm.tick("VN", self.state, self.now)
        cm.tick("VN", self.state, self.now)
        self.fetch.assert_not_called()
        cm.tick("VN", self.state, self.now)
        self.fetch.assert_called_once()
        self.assertNotEqual(self.config.read_bytes(), original)
        self.assertIn(b"remote-cert-tls server", self.config.read_bytes())
        self.marker("healthy")
        cm.tick("VN", self.state, self.now)
        self.assertEqual((cm.STATE / "last-good.ovpn").read_bytes(), self.config.read_bytes())
        self.assertEqual(self.state["good_country"], "VN")
        self.assertEqual(self.state["pending"], "")

    def test_no_switch_healthy_or_starting(self):
        for status in ("healthy", "starting", "stopping"):
            self.marker(status)
            self.state["failures"] = 2
            cm.tick("VN", self.state, self.now)
        self.fetch.assert_not_called()

    def test_cooldown(self):
        self.state.update(failures=2, last_attempt=self.now - (cm.COOLDOWN - 1))
        self.marker("unhealthy")
        cm.tick("VN", self.state, self.now)
        self.fetch.assert_not_called()

    def test_no_candidate_retries_catalog_without_restart_cooldown(self):
        self.state["failures"] = 2
        self.fetch.return_value = catalog("JP")
        self.marker("unhealthy")
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.state["last_catalog"], self.now)
        self.assertEqual(self.state["last_attempt"], 0)
        cm.tick("VN", self.state, self.now + 30)
        self.fetch.assert_called_once()
        new = self.now + cm.CATALOG_INTERVAL
        self.marker("unhealthy", new)
        cm.tick("VN", self.state, new)
        self.assertEqual(self.fetch.call_count, 2)

    def test_tcp_unreachable_is_not_written_and_next_is_considered(self):
        original = self.config.read_bytes()
        _, good = sanitize(RAW.replace(b"proto udp", b"proto tcp"), "8.8.8.8")
        _, other = sanitize(RAW.replace(b"proto udp", b"proto tcp").replace(
            b"8.8.8.8", b"9.9.9.9"), "9.9.9.9")
        self.state["failures"] = 2
        self.marker("unhealthy")
        with patch.object(cm, "candidates", return_value=[
            ("8.8.8.8:1194/tcp", good), ("9.9.9.9:1194/tcp", other)
        ]), patch.object(cm, "tcp_reachable", side_effect=[False, True]) as probe:
            cm.tick("VN", self.state, self.now)
            self.assertEqual(probe.call_count, 2)
        self.assertIn("8.8.8.8:1194/tcp", self.state["probe_failures"])
        self.assertEqual(self.config.read_bytes(), other)
        self.assertNotEqual(self.config.read_bytes(), original)
        self.assertEqual(self.state["last_attempt"], self.now)

    def test_all_tcp_unreachable_retains_config(self):
        original = self.config.read_bytes()
        self.state["failures"] = 2
        self.marker("unhealthy")
        with patch.object(cm, "candidates", return_value=[
            ("8.8.8.8:1194/tcp", b"fake candidate")
        ]), patch.object(cm, "tcp_reachable", return_value=False):
            cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), original)
        self.assertEqual(self.state["last_attempt"], 0)
        self.assertEqual(self.state["last_catalog"], self.now)

    def test_tcp_probe_bounded_and_udp_not_probed(self):
        options = [(f"8.8.8.{i}:1194/tcp", b"config") for i in range(1, 21)]
        with patch.object(cm, "tcp_reachable", return_value=False) as probe:
            self.assertIsNone(cm.choose_reachable(options, self.state, self.now))
            self.assertEqual(probe.call_count, cm.MAX_TCP_PROBES)
        with patch.object(cm, "tcp_reachable") as probe:
            self.assertEqual(cm.choose_reachable([("8.8.8.8:1194/udp", b"udp")],
                                                 self.state, self.now),
                             ("8.8.8.8:1194/udp", b"udp"))
            probe.assert_not_called()

    def test_fourth_tcp_relay_is_used_when_first_three_are_unreachable(self):
        options = [(f"8.8.8.{i}:1194/tcp", f"config-{i}".encode())
                   for i in range(1, 5)]
        with patch.object(cm, "tcp_reachable", side_effect=[False, False, False, True]) as probe:
            chosen = cm.choose_reachable(options, self.state, self.now)
        self.assertEqual(chosen, options[3])
        self.assertEqual(probe.call_count, 4)
        self.assertEqual(set(self.state["probe_failures"]), {ep for ep, _ in options[:3]})

    def test_probe_rejects_private_ipv4_and_handles_socket_error(self):
        with patch.object(cm.socket, "create_connection", side_effect=OSError(113, "No route")) as connect:
            self.assertFalse(cm.tcp_reachable("8.8.8.8:1194/tcp"))
            connect.assert_called_once_with(("8.8.8.8", 1194), timeout=cm.PROBE_TIMEOUT)
            with self.assertRaises(ValueError):
                cm.tcp_reachable("10.0.0.1:1194/tcp")
            self.assertEqual(connect.call_count, 1)

    def test_web_fallback_after_empty_csv_and_different_transport(self):
        _, current = sanitize(RAW, "8.8.8.8")
        _, alternate = sanitize(RAW.replace(b"proto udp", b"proto tcp"), "8.8.8.8")
        self.config.write_bytes(current)
        self.state.update(failures=2, recent={"8.8.8.8": self.now - 30})
        self.marker("unhealthy")
        self.web.return_value = [("8.8.8.8:1194/tcp", alternate)]
        with patch.object(cm, "tcp_reachable", return_value=True):
            cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), alternate)
        self.assertIn("8.8.8.8:1194/tcp", self.state["recent"])
        self.assertIn("8.8.8.8:1194/udp", self.web.call_args.args[1])

    def test_web_after_csv_fetch_error(self):
        self.state["failures"] = 2
        self.marker("unhealthy")
        self.fetch.side_effect = OSError("catalog unavailable")
        ep, config = sanitize(RAW, "8.8.8.8")
        self.web.return_value = [(ep, config)]
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), config)

    def test_web_disabled_and_not_called_when_csv_succeeds(self):
        self.state["failures"] = 2
        self.marker("unhealthy")
        cm.tick("VN", self.state, self.now)
        self.web.assert_not_called()
        self.state.update(failures=2, last_attempt=0, last_catalog=0)
        self.marker("unhealthy")
        self.fetch.return_value = catalog("JP")
        with patch.dict(os.environ, {"VPN_MANAGER_WEB_FALLBACK": "false"}):
            cm.tick("VN", self.state, self.now)
        self.web.assert_not_called()

    def test_shared_tcp_probe_budget_and_no_duplicate_download(self):
        self.state["failures"] = 2
        self.marker("unhealthy")
        options = [(f"8.8.8.{i}:1194/tcp", b"config") for i in range(1, 3)]
        self.web.return_value = [("9.9.9.9:1194/tcp", b"config"),
                                 ("9.9.9.9:443/tcp", b"config")]
        with patch.object(cm, "candidates", return_value=options), patch.object(
                cm, "tcp_reachable", return_value=False) as probe:
            cm.tick("VN", self.state, self.now)
        self.assertEqual(probe.call_count, len(options) + 2)
        self.assertTrue({ep for ep, _ in options}.issubset(self.web.call_args.args[1]))

    def test_web_does_not_switch_if_health_recovers(self):
        self.state["failures"] = 2
        self.marker("unhealthy")
        self.fetch.return_value = catalog("JP")
        raw = self.config.read_bytes()
        def fallback(*args):
            self.marker("healthy")
            return [sanitize(RAW, "8.8.8.8")]
        self.web.side_effect = fallback
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), raw)

    def test_no_eligible_retains_config(self):
        self.state["failures"] = 2
        self.fetch.return_value = catalog("JP")
        self.marker("unhealthy")
        raw = self.config.read_bytes()
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), raw)

    def test_defer_if_gateway_recovers_during_fetch(self):
        self.state["failures"] = 2
        self.marker("unhealthy")
        raw = self.config.read_bytes()
        def fetch():
            self.marker("healthy")
            return catalog()
        self.fetch.side_effect = fetch
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), raw)

    def test_no_blind_rollback_when_candidate_unhealthy(self):
        self.marker("unhealthy")
        current = self.config.read_bytes()
        previous = b"previous verified fixture"
        (cm.STATE / "last-good.ovpn").write_bytes(previous)
        self.state.update(failures=2, last_attempt=self.now - 200,
                          pending=digest(current), pending_kind="candidate",
                          pending_since=self.now - 200, pending_country="VN",
                          good=digest(previous), good_country="VN")
        self.fetch.return_value = catalog("JP")
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), current)
        self.assertEqual((cm.STATE / "last-good.ovpn").read_bytes(), previous)
        self.fetch.assert_called_once()

    def test_candidate_grace_before_next_switch(self):
        self.marker("unhealthy")
        current = self.config.read_bytes()
        self.state.update(failures=2, last_attempt=self.now - cm.COOLDOWN,
                          pending=digest(current), pending_kind="candidate",
                          pending_since=self.now - cm.PENDING_GRACE + 1,
                          pending_country="VN")
        cm.tick("VN", self.state, self.now)
        self.fetch.assert_not_called()
        self.assertEqual(self.config.read_bytes(), current)
        now = self.now + 1
        self.marker("unhealthy", now)
        with patch.object(cm.time, "time", return_value=now):
            cm.tick("VN", self.state, now)
        self.fetch.assert_called_once()
        self.assertNotEqual(self.config.read_bytes(), current)

    def test_failed_active_cooldown_refreshed_after_long_uptime(self):
        old_ep, old = sanitize(RAW, "8.8.8.8")
        self.config.write_bytes(old)
        self.marker("unhealthy")
        self.state.update(failures=2, good=digest(old), good_country="VN",
                          recent={old_ep: self.now - cm.RETRY_ENDPOINT - 1})
        new_ep, new = sanitize(RAW.replace(b"8.8.8.8", b"9.9.9.9"), "9.9.9.9")
        with patch.object(cm, "candidates", return_value=[(new_ep, new)]):
            cm.tick("VN", self.state, self.now)
        self.assertEqual(self.state["recent"][old_ep], self.now)
        now = self.now + cm.PENDING_GRACE + 1
        self.marker("unhealthy", now)
        self.state["failures"] = 2
        with patch.object(cm, "candidates", return_value=[(old_ep, old)]), patch.object(
                cm.time, "time", return_value=now):
            cm.tick("VN", self.state, now)
        self.assertEqual(self.config.read_bytes(), new)

    def test_csv_cache_recovers_when_catalog_becomes_empty(self):
        ep, cfg = sanitize(RAW, "8.8.8.8")
        alternate = sanitize(RAW.replace(b"8.8.8.8", b"9.9.9.9"), "9.9.9.9")
        self.marker("unhealthy")
        self.state["failures"] = 2
        with patch.object(cm, "candidates", return_value=[(ep, cfg), alternate]):
            cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), cfg)
        self.assertEqual(len(cm.read_cache("VN", self.now)), 2)
        self.assertEqual((cm.STATE / "catalog-cache.json").stat().st_mode & 0o777, 0o600)
        now = self.now + cm.PENDING_GRACE + 1
        self.marker("unhealthy", now)
        self.state["failures"] = 2
        self.fetch.return_value = catalog("JP")
        with self.assertLogs(cm.log, level="INFO") as logs, patch.object(
                cm.time, "time", return_value=now):
            cm.tick("VN", self.state, now)
        self.assertEqual(self.config.read_bytes(), alternate[1])
        self.assertTrue(any("event=relay_attempt" in line and "source=cache" in line
                            for line in logs.output))

    def test_cache_expiry_country_and_unsafe_content(self):
        ep, cfg = sanitize(RAW, "8.8.8.8")
        cm.update_cache("VN", self.now, [(ep, cfg)], {})
        self.assertEqual(cm.read_cache("JP", self.now), {})
        self.assertEqual(cm.read_cache("VN", self.now + cm.CACHE_TTL), {})
        cm.update_cache("VN", self.now, [(ep, cfg + b"up /bin/sh\n")], {})
        self.assertEqual(cm.read_cache("VN", self.now), {})
        (cm.STATE / "catalog-cache.json").write_text("broken")
        self.assertEqual(cm.read_cache("VN", self.now), {})

    def test_cache_bounded_and_preserves_old_timestamp(self):
        fresh = [sanitize(RAW.replace(b"8.8.8.8", f"8.8.8.{i}".encode()), f"8.8.8.{i}")
                 for i in range(1, 22)]
        cm.update_cache("VN", self.now, fresh, {})
        cached = cm.read_cache("VN", self.now)
        self.assertEqual(len(cached), cm.MAX_CACHED_RELAYS)
        cm.update_cache("VN", self.now + 10, [fresh[1]], cached)
        updated = cm.read_cache("VN", self.now + 10)
        self.assertEqual(updated[fresh[0][0]][0], self.now)
        self.assertEqual(updated[fresh[1][0]][0], self.now + 10)

    def test_cache_not_used_if_gateway_recovers(self):
        ep, cfg = sanitize(RAW, "8.8.8.8")
        cm.update_cache("VN", self.now, [(ep, cfg)], {})
        self.state["failures"] = 2
        self.marker("unhealthy")
        original = self.config.read_bytes()
        def fetch():
            self.marker("healthy")
            return catalog("JP")
        self.fetch.side_effect = fetch
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), original)


class GatewayScriptTests(unittest.TestCase):
    def test_snapshot_and_restart_on_config_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            configdir, healthdir, gluetun = [root / x for x in ("config", "health", "gluetun")]
            for directory in (configdir, healthdir, gluetun):
                directory.mkdir()
            config = configdir / "custom.ovpn"
            config.write_bytes(b"seed")
            stub = root / "fake-gluetun"
            stub.write_text('#!/bin/sh\nif [ "$1" = healthcheck ]; then exit 0; fi\n'
                            'trap "exit 0" TERM\nwhile :; do sleep 0.03; done\n')
            stub.chmod(0o755)
            script = Path(__file__).with_name("gateway-supervisor.sh").read_text()
            script = script.replace("/managed-config", str(configdir)).replace(
                "/managed-health", str(healthdir)).replace(
                "/gluetun/custom.ovpn", str(gluetun / "custom.ovpn")).replace(
                "/tmp/gluetun/ip", str(gluetun / "ip")).replace(
                "/gluetun-entrypoint", str(stub)).replace("sleep 5", "sleep 0.05").replace(
                "sleep 1", "sleep 0.05")
            wrapper = root / "wrapper.sh"
            wrapper.write_text(script)
            proc = subprocess.Popen(["sh", str(wrapper)], stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, start_new_session=True)
            try:
                status = healthdir / "status"
                limit = time.monotonic() + 5
                while time.monotonic() < limit:
                    if status.exists() and status.read_text().startswith("healthy "):
                        break
                    time.sleep(0.04)
                self.assertTrue(status.read_text().startswith("healthy "))
                self.assertEqual((gluetun / "custom.ovpn").read_bytes(), b"seed")
                # Observe IP changes without a network request. Invalid upstream
                # content is ignored and never printed.
                ipfile, history = gluetun / "ip", healthdir / "last-public-ip"

                def wait_ip(expected):
                    deadline = time.monotonic() + 3
                    while time.monotonic() < deadline:
                        if history.exists() and history.read_text().strip() == expected:
                            return
                        time.sleep(0.04)
                    self.fail("IP observation not persisted")

                ipfile.write_text("192.0.2.1\n")
                wait_ip("192.0.2.1")
                ipfile.write_text("secret-value\n")
                time.sleep(0.15)
                self.assertEqual(history.read_text().strip(), "192.0.2.1")
                ipfile.write_text("198.51.100.2\n")
                wait_ip("198.51.100.2")
                replacement = configdir / "new"
                replacement.write_bytes(b"candidate")
                os.replace(replacement, config)
                out, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err.decode())
                self.assertIn(b"config_changed", out)
                self.assertIn(b"event=vpn.health_changed previous=starting status=healthy", out)
                self.assertIn(b"event=vpn.ip_observed ip=192.0.2.1", out)
                self.assertIn(b"event=vpn.ip_changed old_ip=192.0.2.1 new_ip=198.51.100.2", out)
                self.assertNotIn(b"secret-value", out)
                self.assertTrue(status.read_text().startswith("stopping "))
                self.assertEqual((gluetun / "custom.ovpn").read_bytes(), b"seed")
            finally:
                if proc.poll() is None:
                    import signal
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()


if __name__ == "__main__":
    unittest.main()
