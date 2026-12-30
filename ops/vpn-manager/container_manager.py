"""Recovery sidecar. No Docker API or control socket; only named-volume files."""
import base64
import fcntl
import http.client
import itertools
import json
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
INTERVAL = 15
COOLDOWN = 90
CATALOG_INTERVAL = 60
RETRY_ENDPOINT = 900
PROBE_RETRY = 300
PROBE_TIMEOUT = 3
MAX_TCP_PROBES = 15
MAX_HEALTH_AGE = 30
PENDING_GRACE = 120
MAX_CONFIG = 128 * 1024
CACHE_TTL = 1800
MAX_CACHED_RELAYS = 16
MAX_CACHE_BYTES = MAX_CACHED_RELAYS * (MAX_CONFIG * 2 + 512)
log = logging.getLogger("vpn-manager")


def read_config(path):
    secure_path(path)
    with path.open("rb") as stream:
        raw = stream.read(MAX_CONFIG + 1)
    if not 0 < len(raw) <= MAX_CONFIG:
        raise ValueError("invalid config size")
    return raw


def bootstrap(*, auto=False):
    """Preserve existing config; in explicit auto mode wait for catalog bootstrap."""
    for path in (CONFIG.parent, STATE):
        secure_path(path, directory=True)
        path.chmod(0o700)
    if CONFIG.exists() or CONFIG.is_symlink():
        read_config(CONFIG)
        return True
    if auto:
        log.info("event=bootstrap_waiting_for_catalog")
        return False
    raw = read_config(SEED)
    if not (STATE / "original.ovpn").exists():
        atomic(STATE / "original.ovpn", raw)
    atomic(CONFIG, raw)
    log.info("event=seed_initialized")
    return True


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
    state = defaults()
    path = STATE / "state.json"
    if path.exists():
        secure_path(path)
        state.update(json.loads(path.read_text()))
    return state


def save(state):
    atomic(STATE / "state.json", json.dumps(state).encode())


def read_cache(country, now):
    """Recover only recent, same-country CSV configs that still pass the allowlist."""
    path = STATE / "catalog-cache.json"
    try:
        if not path.exists():
            return {}
        secure_path(path)
        with path.open("rb") as stream:
            raw = stream.read(MAX_CACHE_BYTES + 1)
        if len(raw) > MAX_CACHE_BYTES:
            raise ValueError("cache too large")
        cache = json.loads(raw)
        if cache["country"] != country:
            return {}
        entries = cache["entries"]
        if not isinstance(entries, list) or len(entries) > MAX_CACHED_RELAYS:
            raise ValueError("invalid cache size")
        valid = {}
        for entry in entries:
            try:
                endpoint, ts = entry["endpoint"], entry["seen"]
                if not 0 <= now - ts < CACHE_TTL:
                    continue
                cfg = base64.b64decode(entry["config"], validate=True)
                actual, canonical = sanitize(cfg, endpoint.split(":")[0])
                if (actual, canonical) == (endpoint, cfg):
                    valid[endpoint] = (ts, cfg)
            except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
                continue
        return valid
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        log.warning("event=catalog_cache_ignored")
        return {}


def update_cache(country, now, fresh, cached):
    """Persist a bounded snapshot; failed writes never stop live discovery."""
    if not fresh:
        return
    # Preserve ranking among fresh entries, then retain unused older entries.
    entries = {}
    for ep, cfg in fresh:
        if ep not in entries and len(entries) < MAX_CACHED_RELAYS:
            entries[ep] = (now, cfg)
    for ep, entry in cached.items():
        if ep not in entries and len(entries) < MAX_CACHED_RELAYS:
            entries[ep] = entry
    payload = {"country": country, "entries": [
        {"endpoint": ep, "seen": ts, "config": base64.b64encode(cfg).decode("ascii")}
        for ep, (ts, cfg) in entries.items()
    ]}
    try:
        atomic(STATE / "catalog-cache.json", json.dumps(payload).encode())
    except OSError:
        log.warning("event=catalog_cache_write_failed")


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


def select_relay(country, state, now, excluded):
    """Shared exact-country discovery for bootstrap and recovery."""
    def endpoint_allowed(ep):
        return ep not in excluded and ep.split(":")[0] not in excluded

    cached = read_cache(country, now)
    try:
        fresh = candidates(fetch_catalog(), country, set())
        update_cache(country, now, fresh, cached)
        options = [(ep, cfg) for ep, cfg in fresh if endpoint_allowed(ep)]
        log.info("event=catalog_result source=csv country=%s eligible=%s valid=%s excluded=%s",
                 country, len(options), len(fresh), len(fresh) - len(options))
    except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
        fresh, options = [], []
        log.warning("event=catalog_failed source=csv error_type=%s", type(exc).__name__)

    # Prefer current catalog entries, then official HTML, then still-valid
    # cache entries. Recheck TCP and apply the exact same endpoint cooldowns.
    seen = {ep for ep, _ in fresh}
    sources = {ep: "csv" for ep, _ in options}

    def fallback():
        if country in {"VN", "SG"} and os.getenv("VPN_MANAGER_WEB_FALLBACK", "true").lower() == "true":
            log.info("event=catalog_fallback source=official_web")
            skip = excluded | seen | set(state["probe_failures"])
            offset = state["web_offset"]
            state["web_offset"] = (offset + MAX_DOWNLOADS) % 1000000
            save(state)
            for ep, cfg in web_candidates(country, skip, offset):
                if endpoint_allowed(ep) and ep not in skip and ep not in seen:
                    seen.add(ep)
                    sources[ep] = "official_web"
                    yield ep, cfg

    def cached_options():
        options = [(ep, cfg) for ep, (_, cfg) in cached.items()
                   if endpoint_allowed(ep) and ep not in seen]
        log.info("event=catalog_result source=cache country=%s valid=%s eligible=%s",
                 country, len(cached), len(options))
        for ep, cfg in options:
            sources[ep] = "cache"
            yield ep, cfg

    # Lazy HTML/cache fallback and a shared bounded TCP preflight budget.
    chosen = choose_reachable(itertools.chain(options, fallback(), cached_options()), state, now)
    if chosen is None:
        log.warning("event=no_reachable_relay country=%s", country)
        return None
    endpoint, config = chosen
    return endpoint, config, sources[endpoint]


def bootstrap_catalog(country, state, now):
    """Initialize an empty volume without accepting an arbitrary external seed.

    Persist the same catalog/probe cooldowns and pending journal as recovery.
    No config means the gateway supervisor waits without starting the proxy.
    """
    if CONFIG.exists() or CONFIG.is_symlink():
        read_config(CONFIG)
        return True
    if now - state["last_catalog"] < CATALOG_INTERVAL:
        log.info("event=wait bootstrap_catalog_cooldown country=%s", country)
        return False
    state["last_catalog"] = now
    state["recent"] = {ep: ts for ep, ts in state["recent"].items()
                       if now - ts < RETRY_ENDPOINT}
    state["probe_failures"] = {ep: ts for ep, ts in state["probe_failures"].items()
                               if now - ts < PROBE_RETRY}
    save(state)
    chosen = select_relay(country, state, now, set(state["recent"]))
    if chosen is None:
        log.warning("event=bootstrap_no_relay country=%s", country)
        return False
    endpoint, config, source = chosen
    # Do not overwrite a config installed while the catalog request was running.
    if CONFIG.exists() or CONFIG.is_symlink():
        read_config(CONFIG)
        return True
    applied_at = time.time()
    state["recent"][endpoint] = applied_at
    state.update(pending=digest(config), pending_since=applied_at,
                 pending_kind="candidate", pending_country=country, failures=0,
                 last_attempt=applied_at)
    save(state)
    atomic(CONFIG, config)
    log.info("event=bootstrap_candidate country=%s endpoint=%s source=%s config_hash=%s",
             country, endpoint, source, digest(config))
    return True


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
    # Give a newly loaded candidate time to authenticate. Do not blindly
    # restore last-good: it may be the same dead relay we just escaped.
    if (state["pending"] == wanted
            and now - state["pending_since"] < PENDING_GRACE):
        log.info("event=wait candidate_grace")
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
    active = None
    remote = re.search(rb"(?m)^\s*remote\s+([0-9.]+)\s", raw)
    if remote:
        try:
            active, _ = sanitize(raw, public_ip(remote[1].decode("ascii")))
            excluded.add(active)
        except (ValueError, KeyError, UnicodeError):
            # Administrator seed may not pass the strict generator. Do not
            # replace it with an ambiguous configuration for the same IP.
            excluded.add(remote[1].decode("ascii"))

    chosen = select_relay(country, state, now, excluded)
    if chosen is None:
        return
    endpoint, config, source = chosen
    if health(time.time(), wanted) != "unhealthy" or read_config(CONFIG) != raw:
        log.info("event=defer configuration_or_health_changed")
        return
    applied_at = time.time()
    failures = state["failures"]
    # Refresh the cooldown of the failed active endpoint at replacement,
    # even if it was last selected/verified hours ago.
    if active:
        state["recent"][active] = applied_at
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
    auto_bootstrap = os.getenv("VPN_MANAGER_AUTO_BOOTSTRAP", "false").lower()
    if (not re.fullmatch(r"[A-Z]{2}", country) or enabled not in {"true", "false"}
            or web_enabled not in {"true", "false"} or auto_bootstrap not in {"true", "false"}):
        log.error("event=invalid_environment")
        return 2
    try:
        secure_path(STATE, directory=True)
        with (STATE / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            ready = bootstrap(auto=(auto_bootstrap == "true"))
            log.info("event=manager_ready enabled=%s country=%s web_fallback=%s auto_bootstrap=%s interval=%s "
                     "cooldown=%s catalog_interval=%s candidate_grace=%s max_tcp_probes=%s",
                     enabled, country, web_enabled, auto_bootstrap, INTERVAL, COOLDOWN, CATALOG_INTERVAL,
                     PENDING_GRACE, MAX_TCP_PROBES)
            while True:
                if enabled == "true":
                    try:
                        if ready:
                            tick(country, load(), time.time())
                        else:
                            ready = bootstrap_catalog(country, load(), time.time())
                    except Exception as exc:
                        log.warning("event=manager_deferred error_type=%s", type(exc).__name__)
                time.sleep(INTERVAL)
    except Exception as exc:
        log.error("event=manager_start_failed error_type=%s", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
