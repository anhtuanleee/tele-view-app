"""Host-side recovery of a single opt-in VPN Gateway; never reacts to media errors."""
import base64
import csv
import fcntl
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import shlex
import stat
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

CATALOG = "https://www.vpngate.net/api/iphone/"
CONFIG = Path("/etc/teleview/vpngate/custom.ovpn")
STATE = Path("/var/lib/teleview-vpn-manager")
THRESHOLD = 3
COOLDOWN = 600
RETRY_ENDPOINT = 3600
MAX_CATALOG = 8 * 1024 * 1024
# Gluetun parses the custom config before OpenVPN: emit only tcp/udp,
# even when the source uses an OpenVPN-specific client/IPv4 alias.
PROTOS = {"udp": "udp", "udp4": "udp", "tcp": "tcp",
          "tcp-client": "tcp", "tcp4": "tcp", "tcp4-client": "tcp"}
CIPHERS = {"AES-128-CBC", "AES-256-CBC", "AES-128-GCM", "AES-256-GCM"}
IGNORE = {"client", "dev", "resolv-retry", "nobind", "persist-key",
          "persist-tun", "verb", "auth-user-pass", "auth-nocache", "mute",
          "reneg-sec", "connect-retry", "connect-retry-max", "explicit-exit-notify",
          "remote-cert-tls", "tls-version-min", "data-ciphers", "data-ciphers-fallback", "tls-client"}
log = logging.getLogger("vpn-manager")


def atomic(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".manager-")
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        dfd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def secure_path(path, directory=False):
    s = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(s.st_mode) or s.st_uid != 0 or s.st_mode & 0o022:
        raise ValueError("insecure path")


def public_ip(value):
    ip = ipaddress.IPv4Address(value)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError("not public unicast")
    return str(ip)


def pem(block, tag):
    kinds = ("CERTIFICATE",) if tag != "key" else (
        "PRIVATE KEY", "RSA PRIVATE KEY", "EC PRIVATE KEY")
    pattern = re.compile(r"-----BEGIN (" + "|".join(kinds) +
                         r")-----\n([A-Za-z0-9+/=\n]+)\n-----END \1-----")
    pos, count, normalized = 0, 0, []
    block = block.strip()
    for match in pattern.finditer(block):
        if block[pos:match.start()].strip():
            raise ValueError("unexpected PEM content")
        body = base64.b64decode(match[2].replace("\n", ""), validate=True)
        if not body:
            raise ValueError("empty PEM")
        normalized.append(match[0])
        pos, count = match.end(), count + 1
    if block[pos:].strip() or not 1 <= count <= (8 if tag == "ca" else 1):
        raise ValueError("invalid PEM")
    return "\n".join(normalized)


def sanitize(raw, advertised_ip):
    """Never pass arbitrary downloaded directives to OpenVPN."""
    if not 0 < len(raw) <= 128 * 1024:
        raise ValueError("config size")
    ip = public_ip(advertised_ip)
    remote, proto, cipher, auth = None, None, None, None
    blocks, tag, lines = {}, None, []
    for original in raw.decode("ascii").splitlines():
        line = original.strip()
        if tag:
            if line == "</" + tag + ">":
                blocks[tag] = pem("\n".join(lines), tag)
                tag, lines = None, []
            else:
                lines.append(line)
            continue
        if not line or line.startswith(("#", ";")):
            continue
        if line in ("<ca>", "<cert>", "<key>"):
            tag = line[1:-1]
            if tag in blocks:
                raise ValueError("duplicate PEM")
            continue
        parts = shlex.split(line, comments=True)
        if not parts:
            continue
        key, args = parts[0], parts[1:]
        if key == "remote":
            if remote is not None or len(args) not in (2, 3) or public_ip(args[0]) != ip:
                raise ValueError("unexpected remote")
            if not args[1].isdigit() or not 1 <= int(args[1]) <= 65535:
                raise ValueError("invalid port")
            remote = (int(args[1]), PROTOS[args[2]] if len(args) == 3 else None)
        elif key == "proto":
            if proto is not None or len(args) != 1:
                raise ValueError("invalid proto")
            proto = PROTOS[args[0]]
        elif key == "cipher":
            if cipher is not None or len(args) != 1 or args[0] not in CIPHERS:
                raise ValueError("unsupported cipher")
            cipher = args[0]
        elif key == "auth":
            if auth is not None or len(args) != 1 or args[0] not in {"SHA1", "SHA256", "SHA512"}:
                raise ValueError("unsupported auth")
            auth = args[0]
        elif key in IGNORE:
            # Recreated below; none of the untrusted arguments are forwarded.
            continue
        else:
            raise ValueError("unsupported directive")
    if tag or not remote or "ca" not in blocks or ("cert" in blocks) != ("key" in blocks):
        raise ValueError("missing required config fields")
    protocol = remote[1] or proto
    if protocol is None or (remote[1] and proto and remote[1] != proto):
        raise ValueError("ambiguous protocol")
    output = ["client", "dev tun", f"proto {protocol}", f"remote {ip} {remote[0]}",
              "nobind", "persist-key", "persist-tun", "auth-user-pass", "auth-nocache",
              "remote-cert-tls server", "tls-version-min 1.2", "verb 1"]
    algorithms = "AES-256-GCM:AES-128-GCM"
    if cipher and cipher.endswith("-CBC"):
        algorithms += ":" + cipher
        output += ["cipher " + cipher, "data-ciphers-fallback " + cipher]
    output += ["data-ciphers " + algorithms, "auth " + (auth or "SHA256")]
    for key, value in blocks.items():
        output += ["<" + key + ">", value, "</" + key + ">"]
    return f"{ip}:{remote[0]}/{protocol}", ("\n".join(output) + "\n").encode("ascii")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("catalog redirected")


def fetch_catalog():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(CATALOG, timeout=20) as response:
        raw = response.read(MAX_CATALOG + 1)
    if len(raw) > MAX_CATALOG:
        raise ValueError("catalog too large")
    return raw


def candidates(raw, country, excluded_ips):
    rows = raw.decode("utf-8-sig").splitlines()
    if len(rows) < 3 or rows[0].strip() != "*vpn_servers" or not rows[1].startswith("#"):
        raise ValueError("invalid catalog")
    csv.field_size_limit(200000)
    records = csv.DictReader(io.StringIO("\n".join([rows[1][1:]] + rows[2:])))
    required = {"IP", "CountryShort", "Score", "Uptime", "OpenVPN_ConfigData_Base64"}
    if not required.issubset(records.fieldnames or []):
        raise ValueError("catalog schema")
    eligible = []
    total = matching = invalid = excluded = 0
    for row in records:
        if row.get("IP") == "*":
            continue
        total += 1
        if row.get("CountryShort") != country:
            continue
        matching += 1
        try:
            ip = public_ip(row["IP"])
            if ip in excluded_ips:
                excluded += 1
                continue
            score, uptime = int(row["Score"]), int(row["Uptime"])
            raw_config = base64.b64decode(row["OpenVPN_ConfigData_Base64"], validate=True)
            endpoint, config = sanitize(raw_config, ip)
            eligible.append((score, uptime, endpoint, config))
        except (ValueError, TypeError, KeyError, UnicodeError):
            invalid += 1
            continue
    log.info("event=catalog_csv_summary country=%s total=%s matching=%s invalid=%s excluded=%s valid=%s",
             country, total, matching, invalid, excluded, len(eligible))
    eligible.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [(endpoint, config) for _, _, endpoint, config in eligible]


def docker(*args, timeout=25):
    return subprocess.run(["/usr/bin/docker", *args], check=True,
                          capture_output=True, timeout=timeout).stdout


def inspect(name):
    item = json.loads(docker("inspect", "--type", "container", name))[0]
    labels = item["Config"].get("Labels") or {}
    env = set(item["Config"].get("Env") or [])
    if (item["Name"] != "/" + name or labels.get("com.docker.compose.service") != "vpngate"
            or not labels.get("com.docker.compose.project")
            or item["HostConfig"].get("Privileged")
            or any((item["HostConfig"].get("PortBindings") or {}).values())
            or not {"VPN_SERVICE_PROVIDER=custom", "VPN_TYPE=openvpn",
                    "OPENVPN_CUSTOM_CONFIG=/gluetun/custom.ovpn", "FIREWALL=on",
                    "HEALTH_RESTART_VPN=on"}.issubset(env)
            or not any(m.get("Type") == "bind" and m.get("Source") == str(CONFIG)
                       and m.get("Destination") == "/gluetun/custom.ovpn" and not m.get("RW")
                       for m in item["Mounts"])):
        raise ValueError("gateway identity/guard mismatch")
    health = item["State"].get("Health", {}).get("Status", "none")
    return item["Id"], health if item["State"]["Running"] else "stopped"


def restart_and_wait(name, identity, expected):
    # Never start a stopped gateway or restart an unrelated replacement.
    current, health = inspect(name)
    if current != identity or health == "stopped":
        raise ValueError("gateway replaced or stopped")
    docker("restart", "--time", "10", identity, timeout=30)
    deadline = time.monotonic() + 100
    while time.monotonic() < deadline:
        current, health = inspect(name)
        if current != identity or health == "stopped":
            raise ValueError("gateway replaced or stopped")
        if health == "healthy":
            actual = docker("exec", identity, "cat", "/gluetun/custom.ovpn")
            if digest(actual) != expected:
                raise ValueError("bind mount not refreshed")
            return True
        time.sleep(5)
    return False


def defaults():
    return {"failures": 0, "last_attempt": 0, "recent": {}, "pending": "", "good": ""}


def load_state():
    path = STATE / "state.json"
    if not path.exists():
        return defaults()
    secure_path(path)
    state = defaults()
    state.update(json.loads(path.read_text()))
    return state


def save(state):
    atomic(STATE / "state.json", json.dumps(state).encode())


def mark_good(state, data):
    atomic(STATE / "last-good.ovpn", data)
    state.update(good=digest(data), pending="", failures=0)
    save(state)


def tick(name, country, state, now):
    try:
        identity, health = inspect(name)
    except (ValueError, subprocess.SubprocessError, OSError):
        state["failures"] = 0
        save(state)
        raise
    current = CONFIG.read_bytes()
    current_hash = digest(current)
    if health == "healthy":
        if state["pending"] == current_hash and digest(
                docker("exec", identity, "cat", "/gluetun/custom.ovpn")) == current_hash:
            mark_good(state, current)
            log.info("event=verified_healthy")
        elif state["failures"]:
            state["failures"] = 0
            save(state)
        return
    if health != "unhealthy":
        state["failures"] = 0
        save(state)
        log.info("event=defer health=%s", health)
        return
    state["failures"] += 1
    save(state)
    if state["failures"] < THRESHOLD or now - state["last_attempt"] < COOLDOWN:
        log.info("event=wait failures=%s", state["failures"])
        return
    # Persist cooldown before any network calls; survive process crashes and reboots.
    state["last_attempt"] = now
    state["recent"] = {ip: ts for ip, ts in state["recent"].items()
                       if now - ts < RETRY_ENDPOINT}
    save(state)
    match = re.search(rb"(?m)^\s*remote\s+([0-9.]+)\s", current)
    excluded = set(state["recent"])
    if match:
        excluded.add(match[1].decode())
    options = candidates(fetch_catalog(), country, excluded)
    if not options:
        log.warning("event=no_eligible_relay country=%s", country)
        return
    endpoint, config = options[0]
    # Health can recover while downloading. Do not disrupt a working tunnel.
    if inspect(name) != (identity, "unhealthy") or CONFIG.read_bytes() != current:
        log.info("event=defer configuration_or_health_changed")
        return
    if not (STATE / "original.ovpn").exists():
        atomic(STATE / "original.ovpn", current)
    state["recent"][endpoint.split(":")[0]] = now
    state["pending"] = digest(config)
    save(state)
    atomic(CONFIG, config)
    log.info("event=relay_attempt endpoint=%s country=%s", endpoint, country)
    if restart_and_wait(name, identity, digest(config)):
        mark_good(state, config)
        log.info("event=recovered endpoint=%s", endpoint)
        return
    log.warning("event=relay_unhealthy endpoint=%s", endpoint)
    # A previous manager-verified configuration may be restored. Never downgrade
    # to an unverified initial file. Let the next tick retry after cooldown.
    good = STATE / "last-good.ovpn"
    if state["good"] and good.exists():
        secure_path(good)
        previous = good.read_bytes()
        if digest(previous) == state["good"] != digest(config):
            if inspect(name) != (identity, "unhealthy") or CONFIG.read_bytes() != config:
                return
            state["pending"] = state["good"]
            save(state)
            atomic(CONFIG, previous)
            docker("restart", "--time", "10", identity, timeout=30)
            log.warning("event=rollback_to_previous_verified_config")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        name = os.environ["VPN_MANAGER_CONTAINER"]
        country = os.environ["VPN_MANAGER_COUNTRY"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) or not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("invalid configuration")
        for path in (CONFIG.parent.parent, CONFIG.parent, STATE):
            secure_path(path, directory=True)
        secure_path(CONFIG)
        with (STATE / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            tick(name, country, load_state(), time.time())
        return 0
    except Exception as exc:
        # No catalog content, config, credentials, environment or raw Docker output.
        log.warning("event=manager_deferred error_type=%s", type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
