"""Bounded fallback to VPN Gate's own public HTML listing and config downloads.

This is a second discovery path, not an independent VPN provider. Only the
official origin is contacted; never follow arbitrary URLs from HTML.
"""
import http.client
import logging
import re
import urllib.request
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from manager import NoRedirect, public_ip, sanitize

ORIGIN = "https://www.vpngate.net"
LIST_URL = ORIGIN + "/en/"
DOWNLOAD = ORIGIN + "/common/openvpn_download.aspx"
MAX_HTML = 4 * 1024 * 1024
MAX_CONFIG = 128 * 1024
MAX_DOWNLOADS = 3
TIMEOUT = 8
log = logging.getLogger("vpn-manager")


def fetch(url, limit):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(url, timeout=TIMEOUT) as response:
        raw = response.read(limit + 1)
    if not raw or len(raw) > limit:
        raise ValueError("invalid web catalog size")
    return raw


class RelayRows(HTMLParser):
    """Collect direct row cells and links. Nested table cells never qualify."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.stack.append({"cells": [], "cell": None, "links": []})
        elif self.stack:
            row = self.stack[-1]
            if tag in {"td", "th"}:
                row["cells"].append("")
                row["cell"] = len(row["cells"]) - 1
            elif tag == "a" and row["cell"] is not None:
                href = dict(attrs).get("href")
                if href and "do_openvpn.aspx" in href:
                    row["links"].append(href)

    def handle_data(self, data):
        if self.stack:
            row = self.stack[-1]
            if row["cell"] is not None:
                row["cells"][row["cell"]] += data + " "

    def handle_endtag(self, tag):
        if not self.stack:
            return
        if tag in {"td", "th"}:
            self.stack[-1]["cell"] = None
        elif tag == "tr":
            row = self.stack.pop()
            if row["links"]:
                self.rows.append(row)


def published_endpoints(raw, country):
    # The existing CSV path works for all country codes. The HTML column
    # uses human-readable names: only explicitly recognized country rows qualify.
    names = {"VN": {"vietnam", "viet nam", "việt nam"}, "SG": {"singapore"}}.get(country)
    if not names:
        return []
    parser = RelayRows()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    result = {}
    matching = 0
    for row in parser.rows:
        cells = row["cells"]
        if len(cells) < 2 or " ".join(cells[0].lower().split()) not in names:
            continue
        matching += 1
        addresses = set(re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", cells[1]))
        for href in row["links"]:
            try:
                url = urlsplit(href)
                if (url.scheme, url.netloc) not in {
                    ("", ""), ("https", "www.vpngate.net")
                } or url.fragment or url.path not in {
                    "do_openvpn.aspx", "/en/do_openvpn.aspx"
                }:
                    continue
                q = parse_qs(url.query, strict_parsing=True, max_num_fields=8)
                if any(len(v) != 1 for v in q.values()) or not set(q) <= {
                    "fqdn", "hid", "ip", "sid", "tcp", "udp"
                }:
                    continue
                ip = public_ip(q["ip"][0])
                hid, sid = q["hid"][0], q["sid"][0]
                if ip not in addresses or not re.fullmatch(r"[0-9]{1,24}", hid) or not re.fullmatch(r"[0-9]{1,24}", sid):
                    continue
                # Try only transport/port pairs explicitly published for that
                # relay. Never guess ports or rewrite a TCP configuration.
                for proto in ("udp", "tcp"):
                    p = q.get(proto, ["0"])[0]
                    if not re.fullmatch(r"[0-9]{1,5}", p) or not 1 <= int(p) <= 65535:
                        continue
                    port = int(p)
                    endpoint = f"{ip}:{port}/{proto}"
                    params = urlencode({"sid": sid, proto: "1", "host": ip,
                                        "port": port, "hid": hid})
                    # VPN Gate publishes this filename suffix in its links.
                    result.setdefault(endpoint, DOWNLOAD + "?" + params +
                                      f"&/vpngate_{ip}_{proto}_{port}.ovpn")
            except (KeyError, ValueError):
                continue
    log.info("event=catalog_web_summary country=%s linked_rows=%s matching=%s published=%s",
             country, len(parser.rows), matching, len(result))
    return list(result.items())


def web_candidates(country, excluded, offset=0):
    if country not in {"VN", "SG"}:
        return
    try:
        endpoints = published_endpoints(fetch(LIST_URL, MAX_HTML), country)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        log.warning("event=catalog_failed source=official_web error_type=%s", type(exc).__name__)
        return
    remaining = [(ep, url) for ep, url in endpoints if ep not in excluded and ep.split(":")[0] not in excluded]
    log.info("event=catalog_result source=official_web country=%s published=%s eligible=%s",
             country, len(endpoints), len(remaining))
    if remaining:
        shift = offset % len(remaining)
        remaining = remaining[shift:] + remaining[:shift]
    for endpoint, url in remaining[:MAX_DOWNLOADS]:
        try:
            ip = endpoint.split(":")[0]
            actual, config = sanitize(fetch(url, MAX_CONFIG), ip)
            if actual != endpoint:
                raise ValueError("endpoint mismatch")
        except (OSError, ValueError, KeyError, http.client.HTTPException) as exc:
            log.warning("event=web_config_rejected endpoint=%s error_type=%s",
                        endpoint, type(exc).__name__)
            continue
        yield actual, config
