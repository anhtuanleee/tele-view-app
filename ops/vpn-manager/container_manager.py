"""Recovery sidecar. No Docker API or control socket; only named-volume files."""
import fcntl
import http.client
import itertools
import logging
import os
import re
import socket
import time
from pathlib import Path

from manager import (atomic, candidates, digest, fetch_catalog, secure_path, sanitize,
                     THRESHOLD, public_ip)
from web_catalog import web_candidates, MAX_DOWNLOADS

CONFIG = Path("/managed-config/custom.ovpn")
STATE = Path("/manager-state")
HEALTH = Path("/managed-health/status")
SEED = Path("/seed/custom.ovpn")
INTERVAL = 30
COOLDOWN = 180
CATALOG_INTERVAL = 120
RETRY_ENDPOINT = 900
PROBE_RETRY = 300
PROBE_TIMEOUT = 3
MAX_TCP_PROBES = 15
MAX_HEALTH_AGE = 30
PENDING_GRACE = 180
MAX_CONFIG = 128 * 1024
log = logging.getLogger("vpn-manager")


def read_config(path):
    secure_path(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_CONFIG + 1)
    if not 0 < len(raw) <= MAX_CONFIG:
        raise ValueError("invalid config size")
    return raw


def bootstrap():
    """Seed an empty named volume from the existing administrator-provided file."""
    for path in (CONFIG.parent, STATE):
        secure_path(path, directory=True)
        path.chmod(0o700)
    if CONFIG.exists():
        read_config(CONFIG)
        return
    raw = read_config(SEED)
    if not (STATE / "original.ovpn").exists():
        atomic(STATE / "original.ovpn", raw)
    atomic(CONFIG, raw)
    log.info("event=seed_initialized")


def health(now, wanted):
    """Fresh heartbeat for the exact immutable snapshot, not a stale container."""
    try:
        secure_path(HEALTH)
        with HEALTH.open("r", encoding="ascii") as stream:
            pieces = stream.read(256).split()
        status, observed, ts = pieces
        if (status not in {"starting", "stopping", "healthy", "unhealthy"}
                or not re.fullmatch(r"[0-9a-f]{64}", observed)
                or not 0 <= now - int(ts) <= MAX_HEALTH_AGE
                or observed != wanted):
            return "unknown"
        return status
    except (OSError, ValueError, UnicodeError):
        return "unknown"


def defaults():
    return {"failures": 0, "last_attempt": 0, "recent": {}, "pending": "",
            "pending_since": 0, "pending_kind": "", "pending_country": "",
            "good": "", "good_country": "", "migration_from": "",
            "last_catalog": 0, "probe_failures": {}, "web_offset": 0}


def load():
    import json
    state = defaults()
    path = STATE / "state.json"
    if path.exists():
        secure_path(path)
        state.update(json.loads(path.read_text()))
    return state


def save(state):
    import json
    atomic(STATE / "state.json", json.dumps(state).encode())


def mark_good(state, raw, country):
    atomic(STATE / "last-good.ovpn", raw)
    state.update(good=digest(raw), good_country=country, pending="",
                 pending_kind="", failures=0)
    save(state)


def migrate_pending_protocol(state, raw, now):
    """Repair only a manager-generated pending config from the older version.

    Keep TLS, endpoint, backups, recent addresses and the attempt cooldown.
    The journaled old/new digests make a crash during migration resumable.
    """
    current = digest(raw)
    old = state["migration_from"]
    if old and current == state["pending"]:
        state["migration_from"] = ""
        save(state)
        return True
    if current not in {state["pending"], old} or state["pending_kind"] not in {"candidate", "rollback"}:
        if old:
            state["migration_from"] = ""
            save(state)
        return False
    match = re.search(rb"(?m)^proto (tcp4-client|udp4)$", raw)
    if not match:
        return False
    remote = re.search(rb"(?m)^remote ([0-9.]+) [0-9]+$", raw)
    if not remote:
        return False
    protocol = b"tcp" if match[1] == b"tcp4-client" else b"udp"
    corrected = raw[:match.start(1)] + protocol + raw[match.end(1):]
    # Exact reproduction by the restricted generator ensures no unexpected
    # directives or changed trust settings are silently promoted.
    try:
        _, canonical = sanitize(raw, remote[1].decode("ascii"))
    except (ValueError, KeyError, UnicodeError):
        return False
    if corrected != canonical or (old and digest(corrected) != state["pending"]):
        return False
    state.update(migration_from=current, pending=digest(corrected),
                 pending_since=now, failures=0)
    save(state)
    atomic(CONFIG, corrected)
    state["migration_from"] = ""
    save(state)
    log.info("event=protocol_migrated proto=%s", protocol.decode("ascii"))
    return True


def tcp_reachable(endpoint):
    """Check the public relay's TCP listener only, from the direct egress network.

    No credentials, traffic payload, content request or TLS downgrade. A TCP
    connection does not establish OpenVPN or verify a certificate.
    """
    address, protocol = endpoint.split("/")
    ip, port = address.split(":")
    ip = public_ip(ip)
    if protocol != "tcp" or not 1 <= int(port) <= 65535:
        raise ValueError("invalid TCP relay")
    try:
        with socket.create_connection((ip, int(port)), timeout=PROBE_TIMEOUT):
            return True
    except OSError:
        return False


def choose_reachable(options, state, now):
    probes = 0
    for endpoint, config in options:
        if endpoint.endswith("/udp"):
            # UDP connect() does not prove peer reachability. Gluetun must
            # establish and authenticate this tunnel normally.
            return endpoint, config
        if endpoint in state["probe_failures"] or probes >= MAX_TCP_PROBES:
            continue
        probes += 1
        if tcp_reachable(endpoint):
            return endpoint, config
        state["probe_failures"][endpoint] = now
        save(state)
        log.warning("event=tcp_relay_unreachable endpoint=%s", endpoint)
    return None


def tick(country, state, now):
    raw = read_config(CONFIG)
    if migrate_pending_protocol(state, raw, now):
        return
    wanted = digest(raw)
    status = health(now, wanted)
    if state["pending"] and state["pending"] != wanted:
        # Interrupted write or explicit administrator change, not a verified relay.
        state.update(pending="", pending_kind="", failures=0)
        save(state)
    if status == "healthy":
        if state["pending"] == wanted:
            kind = state["pending_kind"]
            recovered_country = state["pending_country"]
            mark_good(state, raw, recovered_country)
            log.info("event=recovered kind=%s country=%s config_hash=%s",
                     kind, recovered_country, wanted)
        elif state["failures"]:
            state["failures"] = 0
            save(state)
        return
    if status != "unhealthy":
        if state["failures"]:
            state["failures"] = 0
            save(state)
        log.info("event=defer health=%s", status)
        return
    state["failures"] += 1
    save(state)
    if state["failures"] < THRESHOLD:
        log.info("event=wait failures=%s", state["failures"])
        return
    # Rollback only to a manager-generated, healthy, same-country snapshot.
    if (state["pending"] == wanted and state["pending_kind"] == "candidate"
            and now - state["pending_since"] >= PENDING_GRACE
            and state["good_country"] == country and state["good"] != wanted):
        good = STATE / "last-good.ovpn"
        if good.exists():
            previous = read_config(good)
            if digest(previous) == state["good"] and health(time.time(), wanted) == "unhealthy":
                if read_config(CONFIG) != raw:
                    return
                state.update(pending=state["good"], pending_kind="rollback",
                             pending_since=now, pending_country=country, failures=0,
                             last_attempt=now)
                save(state)
                atomic(CONFIG, previous)
                log.warning("event=rollback_to_previous_verified_config reason=candidate_unhealthy previous_hash=%s next_hash=%s",
                            wanted, digest(previous))
                return
    if now - state["last_attempt"] < COOLDOWN:
        log.info("event=wait cooldown")
        return
    if now - state["last_catalog"] < CATALOG_INTERVAL:
        log.info("event=wait catalog_cooldown")
        return
    # Record lookup attempts separately from actual config replacements. A
    # failed/empty catalog does not impose the longer gateway restart cooldown.
    state["last_catalog"] = now
    state["recent"] = {ip: ts for ip, ts in state["recent"].items()
                       if now - ts < RETRY_ENDPOINT}
    state["probe_failures"] = {ep: ts for ep, ts in state["probe_failures"].items()
                               if now - ts < PROBE_RETRY}
    save(state)
    # Old state keyed attempts by IP. Preserve the cooldown, but track new
    # attempts by exact endpoint so a relay's other published port can work.
    excluded = {k for k in state["recent"] if ":" in k}
    remote = re.search(rb"(?m)^\s*remote\s+([0-9.]+)\s", raw)
    if remote:
        try:
            active, _ = sanitize(raw, public_ip(remote[1].decode("ascii")))
            excluded.add(active)
        except (ValueError, KeyError, UnicodeError):
            # Administrator seed may not pass the strict generator. Do not
            # replace it with an ambiguous configuration for the same IP.
            excluded.add(remote[1].decode("ascii"))

    def endpoint_allowed(ep):
        return ep not in excluded and ep.split(":")[0] not in excluded

    try:
        options = [(ep, cfg) for ep, cfg in candidates(fetch_catalog(), country, set())
                   if endpoint_allowed(ep)]
        log.info("event=catalog_result source=csv country=%s eligible=%s", country, len(options))
    except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
        options = []
        log.warning("event=catalog_failed source=csv error_type=%s", type(exc).__name__)

    def fallback():
        if country == "VN" and os.getenv("VPN_MANAGER_WEB_FALLBACK", "true").lower() == "true":
            log.info("event=catalog_fallback source=official_web")
            skip = excluded | {ep for ep, _ in options} | set(state["probe_failures"])
            offset = state["web_offset"]
            state["web_offset"] = (offset + MAX_DOWNLOADS) % 1000000
            save(state)
            yield from ((ep, cfg) for ep, cfg in web_candidates(country, skip, offset)
                        if endpoint_allowed(ep) and ep not in skip)
    # Lazy fallback: no HTML request if the CSV yielded a suitable candidate.
    # The total TCP preflight budget is shared across both sources.
    chosen = choose_reachable(itertools.chain(options, fallback()), state, now)
    if chosen is None:
        log.warning("event=no_reachable_relay country=%s", country)
        return
    endpoint, config = chosen
    if health(time.time(), wanted) != "unhealthy" or read_config(CONFIG) != raw:
        log.info("event=defer configuration_or_health_changed")
        return
    applied_at = time.time()
    failures = state["failures"]
    source = "csv" if any(ep == endpoint for ep, _ in options) else "official_web"
    state["recent"][endpoint] = applied_at
    state.update(pending=digest(config), pending_since=applied_at,
                 pending_kind="candidate", pending_country=country, failures=0,
                 last_attempt=applied_at)
    save(state)
    atomic(CONFIG, config)
    log.info("event=relay_attempt endpoint=%s country=%s source=%s reason=consecutive_unhealthy "
             "failures=%s previous_hash=%s next_hash=%s",
             endpoint, country, source, failures, wanted, digest(config))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o077)
    country = os.getenv("VPN_MANAGER_COUNTRY", "VN")
    enabled = os.getenv("VPN_MANAGER_ENABLED", "true").lower()
    web_enabled = os.getenv("VPN_MANAGER_WEB_FALLBACK", "true").lower()
    if (not re.fullmatch(r"[A-Z]{2}", country) or enabled not in {"true", "false"}
            or web_enabled not in {"true", "false"}):
        log.error("event=invalid_environment")
        return 2
    try:
        secure_path(STATE, directory=True)
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            bootstrap()
            log.info("event=manager_ready enabled=%s country=%s web_fallback=%s", enabled, country, web_enabled)
            while True:
                if enabled == "true":
                    try:
                        tick(country, load(), time.time())
                    except Exception as exc:
                        log.warning("event=manager_deferred error_type=%s", type(exc).__name__)
                time.sleep(INTERVAL)
    except Exception as exc:
        log.error("event=manager_start_failed error_type=%s", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
