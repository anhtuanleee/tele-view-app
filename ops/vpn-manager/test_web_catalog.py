"""Offline fixtures derived from the documented official listing/link shape."""
import unittest
from unittest.mock import patch
from test_manager import RAW
import web_catalog as web

def row(country="Vietnam", ip="8.8.8.8", href=None, displayed=None):
    href = href or f"do_openvpn.aspx?fqdn=x.opengw.net&amp;hid=123&amp;ip={ip}&amp;sid=456&amp;tcp=443&amp;udp=1194"
    displayed = displayed or ip
    return f'<tr><td><img src="flag.png">{country}</td><td>x.opengw.net<br>{displayed}<br>(ISP)</td><td>10 sessions</td><td><a href="{href}">OpenVPN Config file</a></td></tr>'

def html(*rows):
    return ("<html><table>" + "".join(rows) + "</table></html>").encode()

class WebCatalogTests(unittest.TestCase):
    def test_summary_distinguishes_country_and_unrecognized_endpoints(self):
        with self.assertLogs(web.log, level="INFO") as logs:
            web.published_endpoints(html(row("Japan")), "VN")
            web.published_endpoints(html(row(ip="10.0.0.1")), "VN")
        self.assertIn("linked_rows=1 matching=0 published=0", logs.output[0])
        self.assertIn("linked_rows=1 matching=1 published=0", logs.output[1])

    def test_only_vietnam_public_and_matching_address(self):
        data = html(row(), row("Japan", "9.9.9.9"), row(ip="10.0.0.1"),
                    row(ip="9.9.9.9", displayed="1.1.1.1"))
        result = web.published_endpoints(data, "VN")
        self.assertEqual([x[0] for x in result], ["8.8.8.8:1194/udp", "8.8.8.8:443/tcp"])
        for _, url in result:
            self.assertTrue(url.startswith(web.DOWNLOAD + "?"))
        self.assertEqual(web.published_endpoints(data, "JP"), [])

    def test_singapore_isolated_from_vietnam(self):
        data = html(row("Vietnam"), row("Singapore", "9.9.9.9"), row("Singapore-ish", "1.1.1.1"))
        self.assertEqual([x[0] for x in web.published_endpoints(data, "SG")],
                         ["9.9.9.9:1194/udp", "9.9.9.9:443/tcp"])
        self.assertEqual([x[0] for x in web.published_endpoints(data, "VN")],
                         ["8.8.8.8:1194/udp", "8.8.8.8:443/tcp"])

    def test_external_unknown_and_duplicate_fields_rejected(self):
        for link in [
            "https://bad.example/en/do_openvpn.aspx?hid=1&ip=8.8.8.8&sid=2&tcp=443",
            "//bad.example/en/do_openvpn.aspx?hid=1&ip=8.8.8.8&sid=2&tcp=443",
            "do_openvpn.aspx?hid=1&ip=8.8.8.8&sid=2&tcp=443&tcp=1234",
            "do_openvpn.aspx?hid=1&ip=8.8.8.8&sid=2&tcp=443&redirect=http://evil",
            "do_openvpn.aspx?hid=1&ip=8.8.8.8&sid=2&tcp=65536",
        ]:
            with self.subTest(link=link):
                self.assertEqual(web.published_endpoints(html(row(href=link)), "VN"), [])

    def test_excludes_exact_endpoint_and_preserves_tls(self):
        tcp = RAW.replace(b"proto udp", b"proto tcp").replace(b"1194", b"443")
        with patch.object(web, "fetch", side_effect=[html(row()), tcp]) as fetch:
            options = list(web.web_candidates("VN", {"8.8.8.8:1194/udp"}))
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0][0], "8.8.8.8:443/tcp")
        self.assertIn(b"remote-cert-tls server", options[0][1])
        self.assertIn(b"tls-version-min 1.2", options[0][1])
        self.assertEqual(fetch.call_count, 2)

    def test_reject_download_mismatch_and_unsafe_directive(self):
        with patch.object(web, "fetch", side_effect=[
            html(row()), RAW.replace(b"1194", b"1195"), RAW + b"up /bin/sh\n"
        ]):
            self.assertEqual(list(web.web_candidates("VN", set())), [])

    def test_download_budget(self):
        listing = html(*(row(ip=f"8.8.8.{n}") for n in range(1, 6)))
        with patch.object(web, "fetch", side_effect=[listing] + [b"bad"] * web.MAX_DOWNLOADS) as fetch:
            self.assertEqual(list(web.web_candidates("VN", set())), [])
        self.assertEqual(fetch.call_count, 1 + web.MAX_DOWNLOADS)

    def test_rotates_past_previously_invalid_config_batch(self):
        listing = html(row(ip="8.8.8.8"), row(ip="9.9.9.9"))
        tcp = RAW.replace(b"8.8.8.8", b"9.9.9.9").replace(
            b"proto udp", b"proto tcp").replace(b"1194", b"443")
        with patch.object(web, "fetch", side_effect=[listing, tcp]) as fetch:
            candidate = next(web.web_candidates("VN", set(), offset=3))
        self.assertEqual(candidate[0], "9.9.9.9:443/tcp")
        self.assertIn("host=9.9.9.9", fetch.call_args.args[0])

    def test_catalog_error_no_candidate(self):
        with patch.object(web, "fetch", side_effect=OSError("offline")):
            self.assertEqual(list(web.web_candidates("VN", set())), [])

if __name__ == "__main__":
    unittest.main()
