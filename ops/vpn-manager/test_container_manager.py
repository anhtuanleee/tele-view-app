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
        self.now = int(time.time())
        patch.object(cm.time, "time", return_value=self.now).start()
        cm.bootstrap()

    def tearDown(self):
        patch.stopall()
        self.tmp.cleanup()

    def marker(self, status, ts=None, hash_=None):
        self.status.write_text(f"{status} {hash_ or digest(self.config.read_bytes())} "
                               f"{self.now if ts is None else ts}\n")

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
        self.state.update(failures=2, last_attempt=self.now - 599)
        self.marker("unhealthy")
        cm.tick("VN", self.state, self.now)
        self.fetch.assert_not_called()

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

    def test_rollback_verified_same_country_once(self):
        self.marker("unhealthy")
        current = self.config.read_bytes()
        previous = b"previous verified fixture"
        (cm.STATE / "last-good.ovpn").write_bytes(previous)
        self.state.update(failures=2, last_attempt=self.now - 200,
                          pending=digest(current), pending_kind="candidate",
                          pending_since=self.now - 200, pending_country="VN",
                          good=digest(previous), good_country="JP")
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), current)
        self.state["good_country"] = "VN"
        cm.tick("VN", self.state, self.now)
        self.assertEqual(self.config.read_bytes(), previous)
        self.assertEqual(self.state["pending_kind"], "rollback")
        self.fetch.assert_not_called()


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
                replacement = configdir / "new"
                replacement.write_bytes(b"candidate")
                os.replace(replacement, config)
                out, err = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, err.decode())
                self.assertIn(b"config_changed", out)
                self.assertTrue(status.read_text().startswith("stopping "))
                self.assertEqual((gluetun / "custom.ovpn").read_bytes(), b"seed")
            finally:
                if proc.poll() is None:
                    import signal
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()


if __name__ == "__main__":
    unittest.main()
