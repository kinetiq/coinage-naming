"""Unit tests for coinage.domains and coinage.dnsquery. No network: every socket and urllib call is mocked."""

from __future__ import annotations

import io
import json
import os
import socket
import sqlite3
import struct
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "coinage" / "engine"))

from coinage import dnsquery, domains  # noqa: E402
from coinage.domains import DomainResult, HttpReply  # noqa: E402

VERISIGN_NO_MATCH = """No match for "ZQXV-COINAGE-TEST-8841.COM".
>>> Last update of whois database: 2026-12-01T20:25:58Z <<<

NOTICE: The expiration date displayed in this record is the date the
registrar's sponsorship of the domain name registration in the registry is
currently set to expire. This date does not necessarily reflect the expiration
date of the domain name registrant's agreement with the sponsoring
registrar.  Users may consult the sponsoring registrar's Whois database to
view the registrar's reported date of expiration for this registration.
"""

VERISIGN_REGISTERED = """   Domain Name: GOOGLE.COM
   Registry Domain ID: 2138514_DOMAIN_COM-VRSN
   Registrar WHOIS Server: whois.markmonitor.com
   Creation Date: 1997-09-15T04:00:00Z
   Registrar: MarkMonitor Inc.
"""

SO_NOT_FOUND = """Domain Name: zqxv-coinage-test-8841.so
The queried object does not exist: No Object Found
>>> Last update of WHOIS database: 2026-12-01T20:11:32.323Z <<<
"""

GG_REGISTERED = """Domain:
     google.gg

Domain Status:
     Active

Registrar:
     MarkMonitor Inc. (http://www.markmonitor.com)

Relevant dates:
     Registered on 30th April 2003 at 00:00:00.000
"""


def result(domain: str, status: str, confidence: str = "high") -> DomainResult:
    return DomainResult(domain, status, confidence, "rdap", "", "2026-12-01T00:00:00+00:00", {})


class WhoisParserTests(unittest.TestCase):
    def test_verisign_no_match_is_not_found_despite_disclaimer(self):
        self.assertEqual(domains.parse_whois(VERISIGN_NO_MATCH, "zqxv-coinage-test-8841.com")[0], "not_found")

    def test_verisign_record_is_registered(self):
        self.assertEqual(domains.parse_whois(VERISIGN_REGISTERED, "google.com")[0], "registered")

    def test_not_found_with_echoed_domain_name_line(self):
        self.assertEqual(domains.parse_whois(SO_NOT_FOUND, "zqxv-coinage-test-8841.so")[0], "not_found")

    def test_multiline_record_is_registered(self):
        self.assertEqual(domains.parse_whois(GG_REGISTERED, "google.gg")[0], "registered")

    def test_denic_status_lines(self):
        self.assertEqual(domains.parse_whois("Domain: x.de\nStatus: free\n", "x.de")[0], "not_found")
        self.assertEqual(domains.parse_whois("Domain: google.de\nStatus: connect\n", "google.de")[0], "registered")

    def test_other_not_found_phrasings(self):
        for text in ("NOT FOUND\n", "Domain not found.\n", "No Data Found\n", "No entries found for x.io\n",
                     "This domain name has not been registered.\n"):
            self.assertEqual(domains.parse_whois(text, "x.io")[0], "not_found", text)

    def test_throttled_reserved_contradictory_and_empty(self):
        self.assertEqual(domains.parse_whois("Query rate limit exceeded\n", "x.com")[0], "throttled")
        self.assertEqual(domains.parse_whois("This name is reserved by the registry\n", "x.ai")[0], "reserved")
        self.assertEqual(domains.parse_whois("Domain not found\nCreation Date: 2001-01-01\n", "x.io")[0],
                         "contradictory")
        self.assertEqual(domains.parse_whois(None, "x.com")[0], "error")
        self.assertEqual(domains.parse_whois("% comment only\n", "x.com")[0], "unparsed")

    def test_empty_field_followed_by_field_is_not_a_value(self):
        text = "Registrar:\nSome prose here\n"
        self.assertEqual(domains.parse_whois(text, "x.com")[0], "unparsed")


class RdapTests(unittest.TestCase):
    def reply(self, status, body=b""):
        return HttpReply(status, body if isinstance(body, bytes) else json.dumps(body).encode())

    def test_matching_domain_object_is_registered(self):
        obs = domains.interpret_rdap("google.com", "rdap.verisign.com",
                                     self.reply(200, {"objectClassName": "domain", "ldhName": "GOOGLE.COM"}))
        self.assertEqual(obs["outcome"], "registered")

    def test_mismatched_object_is_unparsed(self):
        obs = domains.interpret_rdap("google.com", "h", self.reply(200, {"objectClassName": "domain",
                                                                          "ldhName": "other.com"}))
        self.assertEqual(obs["outcome"], "unparsed")

    def test_404_empty_and_json_bodies(self):
        empty = domains.interpret_rdap("x.com", "rdap.verisign.com", self.reply(404))
        self.assertEqual((empty["outcome"], empty["reliable_404"]), ("not_found", True))
        error = domains.interpret_rdap("x.app", "pubapi.registry.google", self.reply(404, {"errorCode": 404}))
        self.assertEqual(error["outcome"], "not_found")

    def test_404_reserved_and_html(self):
        reserved = self.reply(404, {"errorCode": 404, "description": ["Domain is reserved"]})
        self.assertEqual(domains.interpret_rdap("x.ai", "h", reserved)["outcome"], "reserved")
        html = self.reply(404, b"<html>Not Found</html>")
        self.assertEqual(domains.interpret_rdap("x.ai", "h", html)["outcome"], "unparsed")

    def test_reserved_status_on_200(self):
        doc = {"objectClassName": "domain", "ldhName": "x.ai", "status": ["server reserved"]}
        self.assertEqual(domains.interpret_rdap("x.ai", "h", self.reply(200, doc))["outcome"], "reserved")

    def test_errors(self):
        self.assertEqual(domains.interpret_rdap("x.com", "h", HttpReply(None, error="timeout"))["outcome"], "error")
        self.assertEqual(domains.interpret_rdap("x.com", "h", self.reply(400))["outcome"], "error")

    def test_lookup_retries_then_succeeds(self):
        replies = [HttpReply(503), HttpReply(429, retry_after=1), self.reply(404)]
        with mock.patch.object(domains, "http_get", side_effect=replies) as get, \
                mock.patch.object(domains, "_sleep") as sleep:
            obs = domains.rdap_lookup("x.com", "https://rdap.verisign.com/com/v1/", domains.RateLimiter(1000))
        self.assertEqual(get.call_count, 3)
        self.assertEqual(obs["outcome"], "not_found")
        self.assertIn(mock.call(1.0), sleep.call_args_list)
        self.assertEqual(get.call_args[0][0], "https://rdap.verisign.com/com/v1/domain/x.com")

    def test_lookup_gives_up_after_max_retries(self):
        with mock.patch.object(domains, "http_get", return_value=HttpReply(None, error="timeout")) as get, \
                mock.patch.object(domains, "_sleep"):
            obs = domains.rdap_lookup("x.com", "https://h/", domains.RateLimiter(1000))
        self.assertEqual(get.call_count, domains.MAX_RETRIES + 1)
        self.assertEqual(obs["outcome"], "error")


class NetworkPrimitiveTests(unittest.TestCase):
    def test_http_get_success_and_http_error(self):
        response = mock.MagicMock(status=200, read=mock.Mock(return_value=b"ok"), geturl=mock.Mock(return_value="u"))
        response.__enter__.return_value = response
        with mock.patch("urllib.request.urlopen", return_value=response):
            self.assertEqual(domains.http_get("https://x/", 1, 10).body, b"ok")
        error = urllib.error.HTTPError("https://x/", 404, "nf", {"Retry-After": "3"}, io.BytesIO(b"{}"))
        with mock.patch("urllib.request.urlopen", side_effect=error):
            reply = domains.http_get("https://x/", 1, 10)
        self.assertEqual((reply.status, reply.body, reply.retry_after), (404, b"{}", 3.0))

    def test_http_get_network_failure(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError(socket.timeout())):
            reply = domains.http_get("https://x/", 1, 10)
        self.assertIsNone(reply.status)
        self.assertTrue(reply.retryable)

    def test_whois_raw(self):
        sock = mock.MagicMock()
        sock.recv.side_effect = [b"No match", b""]
        sock.__enter__.return_value = sock
        with mock.patch("socket.create_connection", return_value=sock) as connect:
            self.assertEqual(domains.whois_raw("whois.example", "x.com"), "No match")
        connect.assert_called_once()
        sock.sendall.assert_called_once_with(b"x.com\r\n")
        with mock.patch("socket.create_connection", side_effect=OSError("refused")):
            self.assertIsNone(domains.whois_raw("whois.example", "x.com"))


class DnsTests(unittest.TestCase):
    def response(self, rcode: int, ns: list[str]) -> bytes:
        question = dnsquery.encode_name("example.com") + struct.pack(">HH", 2, 1)
        header = struct.pack(">HHHHHH", 7, 0x8180 | rcode, 1, len(ns), 0, 0)
        answers = b""
        for target in ns:
            rdata = dnsquery.encode_name(target)
            answers += b"\xc0\x0c" + struct.pack(">HHIH", 2, 1, 300, len(rdata)) + rdata
        return header + question + answers

    def test_build_query(self):
        packet = dnsquery.build_query("example.com", query_id=7)
        self.assertEqual(packet[:12], struct.pack(">HHHHHH", 7, 0x0100, 1, 0, 0, 0))
        self.assertTrue(packet.endswith(b"\x07example\x03com\x00\x00\x02\x00\x01"))

    def test_parse_outcomes(self):
        delegated = dnsquery.parse_response(self.response(0, ["ns1.example.net", "ns2.example.net"]), 7)
        self.assertEqual((delegated.outcome, delegated.nameservers), ("delegated", ["ns1.example.net",
                                                                                  "ns2.example.net"]))
        self.assertEqual(dnsquery.parse_response(self.response(3, []), 7).outcome, "nxdomain")
        self.assertEqual(dnsquery.parse_response(self.response(0, []), 7).outcome, "empty")
        self.assertEqual(dnsquery.parse_response(self.response(2, []), 7).outcome, "error")
        self.assertEqual(dnsquery.parse_response(self.response(0, []), 8).outcome, "error")
        self.assertEqual(dnsquery.parse_response(b"\x00", None).outcome, "error")

    def test_query_falls_back_to_second_resolver(self):
        good = self.response(3, [])
        sock = mock.MagicMock()
        sock.__enter__.return_value = sock
        sock.recvfrom.side_effect = [socket.timeout(), (good, ("8.8.8.8", 53))]
        with mock.patch("socket.socket", return_value=sock), mock.patch("random.randint", return_value=7):
            answer = dnsquery.query_ns("example.com")
        self.assertEqual((answer.outcome, answer.resolver), ("nxdomain", "8.8.8.8"))


class HttpProbeTests(unittest.TestCase):
    def test_classify_markers(self):
        self.assertEqual(domains.classify_page(b"Buy this domain at Sedo.com", "", 200)["outcome"], "for_sale")
        self.assertEqual(domains.classify_page(b"x", "https://www.dan.com/buy-domain/x.com", 200)["outcome"],
                         "for_sale")
        self.assertEqual(domains.classify_page(b"<script src=//bodis.com/p.js>", "", 200)["outcome"], "parked")
        godaddy_stub = b'<script>window.onload=function(){window.location.href="/lander"}</script>'
        self.assertEqual(domains.classify_page(godaddy_stub, "", 200)["outcome"], "parked")
        self.assertEqual(domains.classify_page(b"<h1>Welcome to nginx!</h1>" * 40, "", 200)["outcome"],
                         "placeholder")
        content = b"<html><title>Jordan.com shop</title>" + b"<p>real words here</p>" * 40
        self.assertEqual(domains.classify_page(content, "", 200)["outcome"], "active")
        self.assertEqual(domains.classify_page(b"", "", 200)["outcome"], "placeholder")

    def test_probe_falls_back_to_http(self):
        replies = [HttpReply(None, error="SSLError"), HttpReply(200, b"parkingcrew", "http://x.com/")]
        with mock.patch.object(domains, "http_get", side_effect=replies) as get:
            obs = domains.http_probe("x.com")
        self.assertEqual(obs["outcome"], "parked")
        self.assertEqual(get.call_args_list[1][0][0], "http://x.com/")

    def test_probe_all_failed(self):
        with mock.patch.object(domains, "http_get", return_value=HttpReply(None, error="timeout")):
            self.assertEqual(domains.http_probe("x.com")["outcome"], "error")


class DecideTests(unittest.TestCase):
    def decide(self, rdap=None, whois=None, dns="nxdomain"):
        details = {"dns": {"outcome": dns, "nameservers": ["ns1.x.net"] if dns == "delegated" else []}}
        if rdap:
            details["rdap"] = {"host": "h", **rdap}
        if whois:
            details["whois"] = {"server": "w", **whois}
        return domains.decide("x.com", details)

    def test_rdap_registered_and_reserved(self):
        self.assertEqual(self.decide({"outcome": "registered"})[:3], ("registered", "high", "rdap"))
        self.assertEqual(self.decide({"outcome": "reserved"})[0], "reserved")

    def test_reliable_404(self):
        self.assertEqual(self.decide({"outcome": "not_found", "reliable_404": True})[:3],
                         ("likely_available", "high", "rdap"))
        self.assertEqual(self.decide({"outcome": "not_found", "reliable_404": True}, dns="error")[:2],
                         ("likely_available", "medium"))

    def test_dns_delegation_beats_404(self):
        self.assertEqual(self.decide({"outcome": "not_found", "reliable_404": True}, dns="delegated")[:3],
                         ("registered", "medium", "dns"))

    def test_whois_fallbacks(self):
        unreliable = {"outcome": "not_found", "reliable_404": False}
        self.assertEqual(self.decide(unreliable, {"outcome": "registered"})[:3], ("registered", "high", "whois"))
        self.assertEqual(self.decide(unreliable, {"outcome": "not_found", "note": "n"})[:3],
                         ("likely_available", "high", "whois"))
        self.assertEqual(self.decide({"outcome": "error"}, {"outcome": "reserved"})[0], "reserved")

    def test_unreliable_404_alone_is_low(self):
        self.assertEqual(self.decide({"outcome": "not_found", "reliable_404": False}, {"outcome": "error"})[:2],
                         ("likely_available", "low"))
        self.assertEqual(self.decide({"outcome": "not_found", "reliable_404": False}, {"outcome": "error"},
                                     dns="error")[0], "unknown")

    def test_failures_are_unknown_never_available(self):
        self.assertEqual(self.decide({"outcome": "error", "note": "timeout"}, {"outcome": "error"})[0], "unknown")
        self.assertEqual(self.decide({"outcome": "error"}, {"outcome": "unparsed"}, dns="empty")[0], "unknown")
        self.assertEqual(self.decide({"outcome": "error"}, {"outcome": "contradictory"})[0], "unknown")
        self.assertEqual(self.decide(None, None)[0], "unknown")

    def test_dns_only_registered(self):
        self.assertEqual(self.decide({"outcome": "error"}, {"outcome": "error"}, dns="delegated")[:3],
                         ("registered", "medium", "dns"))

    def test_refine_registered(self):
        base = ("registered", "high", "rdap", "e")
        self.assertEqual(domains.refine_registered(*base, {"outcome": "for_sale", "marker": "m"})[0], "for_sale")
        self.assertEqual(domains.refine_registered(*base, {"outcome": "parked", "marker": "m"})[0],
                         "registered_parked")
        self.assertEqual(domains.refine_registered(*base, {"outcome": "active"})[:2], ("registered_active", "high"))
        self.assertEqual(domains.refine_registered(*base, {"outcome": "error"})[0], "registered")


class CheckDomainsTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        domains.ensure_schema(self.conn)
        self.patches = [
            mock.patch.object(domains, "load_bootstrap", return_value={"com": "https://rdap.verisign.com/com/v1/"}),
            mock.patch.object(domains, "dns_lookup", side_effect=self.fake_dns),
            mock.patch.object(domains, "rdap_lookup", side_effect=self.fake_rdap),
            mock.patch.object(domains, "whois_server", return_value="whois.nic.io"),
            mock.patch.object(domains, "whois_lookup", side_effect=self.fake_whois),
            mock.patch.object(domains, "http_probe", return_value={"outcome": "active"}),
        ]
        self.mocks = [p.start() for p in self.patches]

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.conn.close()

    @staticmethod
    def fake_dns(domain):
        return {"outcome": "delegated" if domain.startswith("taken") else "nxdomain", "nameservers": ["ns1.a.b"]}

    @staticmethod
    def fake_rdap(domain, base, limiter):
        if domain.startswith("slow"):
            return {"outcome": "error", "note": "timeout", "host": "rdap.verisign.com"}
        outcome = "registered" if domain.startswith("taken") else "not_found"
        return {"outcome": outcome, "host": "rdap.verisign.com", "reliable_404": True}

    @staticmethod
    def fake_whois(domain, server, limiter):
        return {"outcome": "not_found" if domain.endswith(".so") else "error", "server": server, "note": "n"}

    def test_statuses_order_and_invalid(self):
        out = domains.check_domains(["Taken.com", "free.com", "bad domain", "free.so"], self.conn)
        self.assertEqual([r.status for r in out], ["registered_active", "likely_available", "unknown",
                                                   "likely_available"])
        self.assertEqual(out[0].domain, "taken.com")
        self.assertEqual(out[3].method, "whois")  # .so: no RDAP base anywhere
        self.assertEqual(out[2].evidence, "not a valid domain name")

    def test_timeout_is_unknown_and_not_reused(self):
        first = domains.check_domains(["slow.com"], self.conn)[0]
        self.assertEqual(first.status, "unknown")
        domains.check_domains(["slow.com"], self.conn)
        self.assertEqual(self.mocks[2].call_count, 2)

    def test_cache_reuse_and_expiry(self):
        domains.check_domains(["free.com", "taken.com"], self.conn)
        domains.check_domains(["free.com", "taken.com"], self.conn)
        self.assertEqual(self.mocks[2].call_count, 2)
        old = (datetime.now(timezone.utc) - timedelta(hours=100)).isoformat()
        self.conn.execute("UPDATE domain_check SET checked_at = ? WHERE domain = 'free.com'", (old,))
        cached = domains.check_domains(["free.com"], self.conn, max_age_hours=72)
        self.assertEqual(self.mocks[2].call_count, 3)
        self.assertEqual(cached[0].status, "likely_available")
        row = self.conn.execute("SELECT details_json FROM domain_check WHERE domain = 'free.com'").fetchone()
        self.assertIn("rdap", json.loads(row[0]))

    def test_http_probe_disabled(self):
        out = domains.check_domains(["taken.com"], None, http_probe=False)
        self.assertEqual(out[0].status, "registered")
        self.mocks[5].assert_not_called()

    def test_check_exception_becomes_unknown(self):
        self.mocks[1].side_effect = RuntimeError("boom")
        self.assertEqual(domains.check_domains(["free.com"])[0].status, "unknown")


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"COINAGE_CACHE_DIR": self.tmp.name})
        self.env.start()
        domains._bootstrap = None
        domains._whois_servers = None

    def tearDown(self):
        domains._bootstrap = None
        domains._whois_servers = None
        self.env.stop()
        self.tmp.cleanup()

    def test_fetch_cache_and_extras(self):
        doc = {"services": [[["com", "net"], ["http://x/", "https://rdap.verisign.com/com/v1"]]]}
        with mock.patch.object(domains, "http_get", return_value=HttpReply(200, json.dumps(doc).encode())) as get:
            self.assertEqual(domains.rdap_base("com"), "https://rdap.verisign.com/com/v1/")
            self.assertEqual(domains.rdap_base("io"), domains.RDAP_EXTRAS["io"])
            self.assertIsNone(domains.rdap_base("zz"))
            domains._bootstrap = None
            domains.load_bootstrap()
        self.assertEqual(get.call_count, 1)  # second load came from the disk cache
        self.assertTrue((Path(self.tmp.name) / "rdap-bootstrap.json").exists())

    def test_offline_fallback(self):
        with mock.patch.object(domains, "http_get", return_value=HttpReply(None, error="offline")):
            self.assertEqual(domains.rdap_base("app"), domains.RDAP_FALLBACK["app"])

    def test_whois_server_discovery_cached(self):
        reply = "domain:       IO\nwhois:        whois.nic.io\n"
        with mock.patch.object(domains, "whois_raw", return_value=reply) as raw:
            self.assertEqual(domains.whois_server("io"), "whois.nic.io")
            self.assertEqual(domains.whois_server("io"), "whois.nic.io")
        self.assertEqual(raw.call_count, 1)
        with mock.patch.object(domains, "whois_raw", return_value="domain: APP\nwhois:\nstatus: ACTIVE\n"):
            self.assertIsNone(domains.whois_server("app"))
        self.assertEqual(domains.whois_server("co"), "whois.registry.co")


class RateLimiterTests(unittest.TestCase):
    def test_spacing_per_host(self):
        limiter = domains.RateLimiter(5)
        with mock.patch.object(domains, "_sleep") as sleep:
            limiter.wait("a")
            limiter.wait("b")
            sleep.assert_not_called()
            limiter.wait("a")
        self.assertAlmostEqual(sleep.call_args[0][0], 0.2, delta=0.05)


RULES = {"mode": "modifier_ok", "tlds": ["com", "app", "io"], "exclude_tlds": [],
         "prefixes": ["get", "use"], "suffixes": ["app", "hq"], "budget": {"acquire": None, "renew": None}}


class VariantTests(unittest.TestCase):
    def test_modifier_ok(self):
        self.assertEqual(domains.domain_variants("Thunder Sheet!", RULES), [
            ("thundersheet.com", "exact"), ("thundersheet.app", "exact"), ("thundersheet.io", "exact"),
            ("getthundersheet.com", "prefix"), ("usethundersheet.com", "prefix"),
            ("thundersheetapp.com", "suffix"), ("thundersheethq.com", "suffix")])

    def test_modes(self):
        self.assertEqual(domains.domain_variants("Lumin", {**RULES, "mode": "exact_com"}), [("lumin.com", "exact")])
        self.assertEqual(len(domains.domain_variants("lumin", {**RULES, "mode": "exact_any"})), 3)
        self.assertEqual(domains.domain_variants("lumin", {**RULES, "mode": "ignore"}), [])
        self.assertEqual(domains.domain_variants("lumin", {**RULES, "exclude_tlds": ["io"], "mode": "exact_any"}),
                         [("lumin.com", "exact"), ("lumin.app", "exact")])
        self.assertEqual(domains.domain_variants("Café", {"mode": "exact_com"}), [("cafe.com", "exact")])
        self.assertEqual(domains.domain_variants("!!!", RULES), [])

    def test_hacks(self):
        with mock.patch.object(domains, "known_tlds", return_value={"in", "min", "n", "com", "io"}):
            out = domains.domain_variants("lumin", {**RULES, "mode": "hacks_ok"})
        hacks = [d for d, kind in out if kind == "hack"]
        self.assertEqual(hacks, ["lu.min", "lum.in"])

    def test_hack_needs_two_chars_before_dot(self):
        with mock.patch.object(domains, "known_tlds", return_value={"io"}):
            out = domains.domain_variants("aio", {**RULES, "mode": "hacks_ok"})
        self.assertNotIn("a.io", [d for d, _ in out])


class ScoreTests(unittest.TestCase):
    def test_exact_com_available(self):
        results = [result("lumin.com", "likely_available"), result("lumin.io", "registered")]
        self.assertEqual(domains.availability_score(results, RULES), 100)
        self.assertEqual(domains.availability_score(results, {**RULES, "mode": "exact_com"}), 100)

    def test_exact_com_mode_unavailable_is_zero(self):
        results = [result("lumin.com", "registered_active"), result("lumin.io", "likely_available")]
        self.assertEqual(domains.availability_score(results, {**RULES, "mode": "exact_com"}), 0)
        self.assertIsNone(domains.availability_score([result("lumin.com", "unknown")], {"mode": "exact_com"}))

    def test_other_tlds_and_modifiers_scaled(self):
        results = [result("lumin.com", "registered"), result("lumin.io", "likely_available"),
                   result("getlumin.com", "likely_available")]
        self.assertEqual(domains.availability_score(results, RULES), 75)
        only_prefix = [result("lumin.com", "registered"), result("getlumin.com", "likely_available")]
        self.assertEqual(domains.availability_score(only_prefix, RULES), 70)
        self.assertEqual(domains.availability_score(only_prefix, {**RULES, "mode": "exact_any"}), 0)

    def test_confidence_and_budget(self):
        self.assertEqual(domains.availability_score([result("lumin.com", "likely_available", "medium")], RULES), 90)
        for_sale = [result("lumin.com", "for_sale")]
        self.assertEqual(domains.availability_score(for_sale, RULES), 0)
        self.assertEqual(domains.availability_score(for_sale, {**RULES, "budget": {"acquire": 5000}}), 40)

    def test_ignore_and_empty(self):
        self.assertIsNone(domains.availability_score([result("lumin.com", "likely_available")], {"mode": "ignore"}))
        self.assertIsNone(domains.availability_score([], RULES))

    def test_hack_scored_in_hacks_mode_only(self):
        results = [result("lumin.com", "registered"), result("lum.in", "likely_available")]
        self.assertEqual(domains.availability_score(results, {**RULES, "mode": "hacks_ok"}), 70)
        self.assertEqual(domains.availability_score(results, RULES), 0)


class CliTests(unittest.TestCase):
    def test_main_prints_table(self):
        rows = [DomainResult("x.com", "likely_available", "high", "rdap", "RDAP 404", "t", {})]
        with mock.patch.object(domains, "check_domains", return_value=rows), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(domains.main(["x.com", "--no-http"]), 0)
        self.assertIn("likely_available", out.getvalue())
        self.assertIn("RDAP 404", out.getvalue())


if __name__ == "__main__":
    unittest.main()
