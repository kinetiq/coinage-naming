"""Domain availability engine: RDAP, WHOIS and DNS combined into one verdict per domain.

The ladder per domain: DNS NS lookup (registered evidence only), registry RDAP, WHOIS when RDAP is missing or
inconclusive, then an optional DNS fingerprint on registered domains to tell active sites from parked or for-sale
ones. Timeouts and unparsable replies are `unknown`, never available. No DNS on its own never proves availability.

The engine never connects to a candidate domain's own servers. An earlier HTTP probe fetched each registered
domain's page, and endpoint antivirus flagged one shared parking IP as a botnet server. The fingerprint reads the
nameservers and A records from public resolvers instead.

Some ideas and the WHOIS server notes come from Thingsmith's scripts/check_domains.py (MIT licence,
github.com/samshennan/thingsmith). Its parser marked Verisign .com no-match replies "contradictory" because the
Verisign disclaimer prose mentions "sponsoring registrar"; this parser only trusts anchored `Field: value` lines
for registered markers and reads not-found phrases from the head of the reply, before any disclaimer.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

try:
    from . import dnsquery
except ImportError:  # run as a loose script
    import dnsquery  # type: ignore[no-redef]

STATUSES = ("likely_available", "registered_active", "registered_parked", "for_sale", "reserved",
            "registered", "unknown")
REGISTERED_STATUSES = ("registered_active", "registered_parked", "for_sale", "registered")

BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
CACHE_TTL_SECONDS = 7 * 24 * 3600
USER_AGENT = "coinage-domain-check/0.1"

# TLDs the IANA bootstrap lacks. Each was checked live (2026-12-01): a registered name returns 200 with a
# matching domain object, a random unregistered name returns 404.
RDAP_EXTRAS = {
    "io": "https://rdap.identitydigital.services/rdap/",
    "sh": "https://rdap.identitydigital.services/rdap/",
    "ac": "https://rdap.identitydigital.services/rdap/",
    "me": "https://rdap.identitydigital.services/rdap/",
    "co": "https://rdap.registry.co/co/",
}

# Used only when the bootstrap cannot be fetched and no cached copy exists. Same live checks as above.
RDAP_FALLBACK = {
    "com": "https://rdap.verisign.com/com/v1/",
    "net": "https://rdap.verisign.com/net/v1/",
    "cc": "https://tld-rdap.verisign.com/cc/v1/",
    "app": "https://pubapi.registry.google/rdap/",
    "dev": "https://pubapi.registry.google/rdap/",
    "ai": "https://rdap.identitydigital.services/rdap/",
    "info": "https://rdap.identitydigital.services/rdap/",
    "studio": "https://rdap.identitydigital.services/rdap/",
    "org": "https://rdap.publicinterestregistry.org/rdap/",
    "fm": "https://rdap.centralnic.com/fm/",
    "xyz": "https://rdap.centralnic.com/xyz/",
    "tv": "https://rdap.nic.tv/",
    "tech": "https://rdap.radix.host/rdap/",
    "in": "https://rdap.nixiregistry.in/rdap/",
}

# RDAP hosts where a 404 reliably means "not registered". Verified live: known-registered name -> 200 domain
# object, zqxv-coinage-test-8841.<tld> -> 404 (com, net, cc, app, dev, io, ai, sh, ac, me, info, co, fm, xyz,
# org, tv, tech, in).
RELIABLE_404_HOSTS = frozenset({
    "rdap.verisign.com", "tld-rdap.verisign.com", "pubapi.registry.google", "rdap.identitydigital.services",
    "rdap.registry.co", "rdap.centralnic.com", "rdap.publicinterestregistry.org", "rdap.nic.tv",
    "rdap.radix.host", "rdap.nixiregistry.in",
})

WHOIS_EXTRAS = {"co": "whois.registry.co"}  # whois.nic.co does not resolve (noted by Thingsmith)

TIMEOUTS = {"rdap": 12.0, "whois": 12.0, "dns": 3.0, "bootstrap": 30.0}
MAX_RETRIES = 2
HOST_RATE_PER_SECOND = 5.0
RDAP_MAX_BYTES = 512_000
WHOIS_MAX_BYTES = 64_000
WHOIS_HEAD_LINES = 12

# WHOIS reply patterns, matched per line on lowercased text.
WHOIS_NOT_FOUND = [re.compile(p) for p in (
    r"^no match\b", r"\bnot found\b", r"^no data found", r"^no entries found", r"\bno object found\b",
    r"^status:\s*(free|available)\b", r"^no information available", r"\bhas not been registered\b",
    r"^the queried object does not exist", r"^no such domain", r"^object does not exist",
    r"\bis available for registration\b", r"^domain (name )?(is )?available\b", r"^available\b",
)]
WHOIS_THROTTLED = [re.compile(p) for p in (
    r"rate limit", r"quota exceeded", r"too many requests", r"try again later", r"limit exceeded",
    r"access denied", r"query rate",
)]
RESERVED_MARKERS = [re.compile(p) for p in (
    r"(?<!rights )\breserved\b", r"not available for registration", r"\bpremium\b", r"\bblocked by registry\b",
)]
# Anchored "Field: value" lines that only appear in a registration record. The value sits on the same line or on
# an indented continuation line (.gg style); a bare "Field:" followed by another field does not count.
_VALUE = r"[ \t]*:[ \t]*(?:\r?\n[ \t]+)?\S"
WHOIS_STRONG = re.compile(
    r"^[ \t]*(?:(?:creation date|created(?: on)?|registry domain id|registrar iana id|registry expiry date|"
    r"expir(?:y|ation) date|registration time|registrar|registrant|name ?servers?|nserver)" + _VALUE
    + r"|registered on[ \t]+\S)", re.M | re.I)
WHOIS_STATUS_CONNECT = re.compile(r"^[ \t]*status:[ \t]*(?:connect|active|registered|ok)\b", re.M | re.I)
WHOIS_DOMAIN_FIELD = re.compile(r"^[ \t]*domain(?: name)?[ \t]*:[ \t]*(?:\r?\n[ \t]+)?(\S+)", re.M | re.I)

# DNS fingerprints for registered domains. Checked against 790 registered domains from a live project
# (2026-12-02), where the old HTTP probe had read each page. Nameserver zones match the zone or any host under it.
# An IP key ending in "." matches that prefix; any other key matches the exact address.
SALE_NAMESERVERS = {
    "afternic.com": "Afternic listing",        # 87 of 87 showed a GoDaddy sale lander
    "dan.com": "Dan.com listing",
    "namefind.com": "GoDaddy NameFind listing",
    "namebrightdns.com": "HugeDomains listing",  # 22 of 25 showed a sale page
    "atom.com": "Atom listing",                # the HTTP probe called these active: the page is a sale page
    "squadhelp.com": "Atom listing",
}
PARKING_NAMESERVERS = {
    "sedoparking.com": "Sedo parking",
    "bodis.com": "Bodis parking",
    "parkingcrew.net": "ParkingCrew parking",
    "above.com": "Above parking",
    "parity.domains": "Parity parking",
}
SALE_HOSTS = {
    "13.223.25.84": "HugeDomains sale page",
    "54.243.117.197": "HugeDomains sale page",
    "52.20.84.62": "Atom sale page",
}
PARKING_HOSTS = {
    # GoDaddy parking lander. These four addresses served only parked pages (132 domains).
    "13.248.169.48": "GoDaddy parking",
    "76.223.54.146": "GoDaddy parking",
    "15.197.148.33": "GoDaddy parking",
    "3.33.130.190": "GoDaddy parking",
    # Namecheap parking and URL forwarding.
    "162.255.119.": "Namecheap parking",
    "192.64.119.": "Namecheap parking",
    "104.219.250.37": "parking page host",
    "203.161.32.252": "parking page host",
    # Porkbun default landing pages: placeholder or for-sale pages. One of these shared IPs set off a botnet alert.
    "207.207.210.": "Porkbun parking",
}

# Availability scoring, easy to tune. Points for a likely_available domain by kind, per rules mode.
SCORE_TABLE: dict[str, dict[str, int]] = {
    "exact_com": {"exact_com": 100},
    "exact_any": {"exact_com": 100, "exact_other": 90},
    "exact_preferred": {"exact_com": 100, "exact_other": 70},
    "modifier_ok": {"exact_com": 100, "exact_other": 75, "prefix": 70, "suffix": 65},
    "hacks_ok": {"exact_com": 100, "exact_other": 75, "prefix": 70, "suffix": 65, "hack": 70},
}
TLD_FACTOR = {"io": 1.0, "ai": 1.0, "app": 1.0, "dev": 0.95, "co": 0.9}
TLD_FACTOR_DEFAULT = 0.85
STATUS_FACTOR = {"likely_available": 1.0, "for_sale": 0.4, "registered_parked": 0.15}
CONFIDENCE_FACTOR = {"high": 1.0, "medium": 0.9, "low": 0.7}
MODES = ("exact_com", "exact_any", "exact_preferred", "modifier_ok", "hacks_ok", "ignore")

_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_sleep = time.sleep


@dataclass
class DomainResult:
    """One domain's verdict. `method` is the decisive source; `details` holds observations per method."""

    domain: str
    status: str
    confidence: str
    method: str
    evidence: str
    checked_at: str
    details: dict = field(default_factory=dict)


@dataclass
class HttpReply:
    """A fetched URL: status None means the request failed before any HTTP status."""

    status: int | None
    body: bytes = b""
    final_url: str = ""
    error: str = ""
    retry_after: float | None = None

    @property
    def retryable(self) -> bool:
        return self.status is None or self.status == 429 or self.status >= 500


# ---------------------------------------------------------------------------------------------------------------
# small utilities

def utc_now() -> str:
    """Current UTC time as an ISO string, second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def cache_dir() -> Path:
    """Folder for the RDAP bootstrap and WHOIS server caches (COINAGE_CACHE_DIR overrides the temp dir)."""
    path = Path(os.environ.get("COINAGE_CACHE_DIR") or Path(tempfile.gettempdir()) / "coinage-cache")
    path.mkdir(parents=True, exist_ok=True)
    return path


def normalize_domain(raw: str) -> str | None:
    """Lowercase, strip scheme/path/trailing dot, IDNA-encode; None when it is not a usable domain."""
    text = raw.strip().lower()
    text = re.sub(r"^[a-z]+://", "", text).split("/")[0].rstrip(".")
    try:
        text = text.encode("idna").decode("ascii") if not text.isascii() else text
    except UnicodeError:
        return None
    labels = text.split(".")
    if len(labels) < 2 or len(text) > 253 or not all(_LABEL.match(x) for x in labels):
        return None
    return text


def backoff_seconds(attempt: int, retry_after: float | None = None) -> float:
    """Delay before retry `attempt` (0-based): Retry-After when given (capped), else exponential with jitter."""
    if retry_after is not None:
        return min(max(retry_after, 0.0), 10.0)
    return 0.75 * (2 ** attempt) + random.uniform(0, 0.25)


class RateLimiter:
    """Spaces requests to the same host at least 1/rate seconds apart, across threads."""

    def __init__(self, per_second: float = HOST_RATE_PER_SECOND) -> None:
        self.interval = 1.0 / per_second
        self._next: dict[str, float] = {}
        self._lock = threading.Lock()

    def wait(self, host: str) -> None:
        """Block until this host may be contacted again."""
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(host, 0.0))
            self._next[host] = slot + self.interval
        if slot > now:
            _sleep(slot - now)


# ---------------------------------------------------------------------------------------------------------------
# network primitives (patched in tests)

def http_get(url: str, timeout: float, max_bytes: int, headers: dict[str, str] | None = None) -> HttpReply:
    """GET a URL, following redirects, reading at most max_bytes. Never raises."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return HttpReply(response.status, response.read(max_bytes), response.geturl())
    except urllib.error.HTTPError as exc:
        return HttpReply(exc.code, _safe_read(exc, max_bytes), url, retry_after=_retry_after(exc))
    except Exception as exc:  # URLError, timeouts, SSL errors, resets
        return HttpReply(None, error=_error_name(exc))


def _safe_read(exc: urllib.error.HTTPError, max_bytes: int) -> bytes:
    try:
        return exc.read(max_bytes)
    except Exception:
        return b""


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    value = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return float(value) if value else None
    except ValueError:
        return None


def _error_name(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    inner = type(reason).__name__ if isinstance(reason, BaseException) else ""
    return f"{type(exc).__name__}{':' + inner if inner else ''}"


def whois_raw(server: str, query: str, timeout: float = TIMEOUTS["whois"]) -> str | None:
    """Send one port-43 query; return the decoded reply or None on any socket error."""
    try:
        with socket.create_connection((server, 43), timeout=timeout) as sock:
            sock.sendall((query + "\r\n").encode("ascii"))
            chunks: list[bytes] = []
            total = 0
            while total < WHOIS_MAX_BYTES:
                data = sock.recv(8192)
                if not data:
                    break
                chunks.append(data)
                total += len(data)
        return b"".join(chunks).decode("utf-8", "replace")
    except (OSError, UnicodeError):
        return None


# ---------------------------------------------------------------------------------------------------------------
# endpoint discovery

_bootstrap_lock = threading.Lock()
_bootstrap: dict[str, str] | None = None
_whois_lock = threading.Lock()
_whois_servers: dict[str, str] | None = None


def _read_cache(path: Path) -> dict | None:
    """Return the cached JSON payload if the file exists and is younger than the TTL."""
    try:
        if time.time() - path.stat().st_mtime > CACHE_TTL_SECONDS:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_cache(path: Path, payload: dict) -> None:
    try:
        path.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def parse_bootstrap(doc: dict) -> dict[str, str]:
    """Map tld -> RDAP base URL from an IANA bootstrap document, preferring https URLs."""
    out: dict[str, str] = {}
    for entry in doc.get("services", []):
        tlds, urls = entry[0], entry[1]
        if not urls:
            continue
        base = next((u for u in urls if u.startswith("https://")), urls[0])
        for tld in tlds:
            out[tld.lower().lstrip(".")] = base if base.endswith("/") else base + "/"
    return out


def load_bootstrap(refresh: bool = False) -> dict[str, str]:
    """IANA RDAP bootstrap as tld -> base URL, cached on disk for 7 days; built-in fallback when offline."""
    global _bootstrap
    with _bootstrap_lock:
        if _bootstrap is not None and not refresh:
            return _bootstrap
        path = cache_dir() / "rdap-bootstrap.json"
        doc = None if refresh else _read_cache(path)
        if doc is None:
            reply = http_get(BOOTSTRAP_URL, TIMEOUTS["bootstrap"], 4_000_000)
            if reply.status == 200:
                try:
                    doc = json.loads(reply.body)
                    _write_cache(path, doc)
                except ValueError:
                    doc = None
        if doc is None:
            doc = _read_stale(path)
        _bootstrap = parse_bootstrap(doc) if doc else dict(RDAP_FALLBACK)
        return _bootstrap


def _read_stale(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def rdap_base(tld: str) -> str | None:
    """RDAP base URL for a TLD: bootstrap first, then the verified extras."""
    return load_bootstrap().get(tld) or RDAP_EXTRAS.get(tld)


def known_tlds() -> set[str]:
    """Real single-label ASCII TLDs: bootstrap entries plus the extras."""
    tlds = {t for t in load_bootstrap() if t.isalpha()}
    return tlds | set(RDAP_EXTRAS) | set(WHOIS_EXTRAS)


def whois_server(tld: str, limiter: RateLimiter | None = None) -> str | None:
    """Port-43 server for a TLD, discovered from whois.iana.org and cached on disk for 7 days."""
    global _whois_servers
    if tld in WHOIS_EXTRAS:
        return WHOIS_EXTRAS[tld]
    with _whois_lock:
        path = cache_dir() / "whois-servers.json"
        if _whois_servers is None:
            _whois_servers = _read_cache(path) or {}
        if tld in _whois_servers:
            return _whois_servers[tld] or None
        if limiter:
            limiter.wait("whois.iana.org")
        reply = whois_raw("whois.iana.org", tld)
        if reply is None:
            return None  # do not cache a network failure
        # [ \t]* so an empty "whois:" line cannot capture the next line (Thingsmith's note)
        match = re.search(r"^whois:[ \t]*(\S+)", reply, re.M)
        _whois_servers[tld] = match.group(1) if match else ""
        _write_cache(path, _whois_servers)
        return _whois_servers[tld] or None


# ---------------------------------------------------------------------------------------------------------------
# RDAP

def rdap_lookup(domain: str, base: str, limiter: RateLimiter) -> dict:
    """Query a registry RDAP server with retries; return an observation dict."""
    url = f"{base.rstrip('/')}/domain/{domain}"
    host = urlparse(url).hostname or ""
    reply = HttpReply(None, error="not attempted")
    for attempt in range(MAX_RETRIES + 1):
        limiter.wait(host)
        reply = http_get(url, TIMEOUTS["rdap"], RDAP_MAX_BYTES, {"Accept": "application/rdap+json"})
        if not reply.retryable or attempt == MAX_RETRIES:
            break
        _sleep(backoff_seconds(attempt, reply.retry_after))
    return interpret_rdap(domain, host, reply)


def interpret_rdap(domain: str, host: str, reply: HttpReply) -> dict:
    """Turn an RDAP reply into outcome registered / not_found / reserved / unparsed / error."""
    obs = {"host": host, "code": reply.status, "reliable_404": host in RELIABLE_404_HOSTS}
    if reply.status is None:
        return {**obs, "outcome": "error", "note": reply.error or "no response"}
    doc = _json_object(reply.body)
    if reply.status == 200:
        return {**obs, **_rdap_200(domain, doc)}
    if reply.status == 404:
        return {**obs, **_rdap_404(doc, reply.body)}
    return {**obs, "outcome": "error", "note": f"HTTP {reply.status}"}


def _json_object(body: bytes) -> dict | None:
    try:
        doc = json.loads(body)
    except (ValueError, UnicodeError):
        return None
    return doc if isinstance(doc, dict) else None


def _rdap_200(domain: str, doc: dict | None) -> dict:
    if doc is None:
        return {"outcome": "unparsed", "note": "200 but body is not a JSON object"}
    names = {str(doc.get(k, "")).lower().rstrip(".") for k in ("ldhName", "unicodeName")}
    if doc.get("objectClassName") != "domain" or domain not in names:
        return {"outcome": "unparsed", "note": "200 but object does not identify the domain"}
    statuses = [str(s).lower() for s in doc.get("status", [])]
    remarks = " ".join(_texts(doc.get("remarks", [])))
    if any(_has_marker(s, RESERVED_MARKERS) for s in statuses) or _has_marker(remarks, RESERVED_MARKERS):
        return {"outcome": "reserved", "statuses": statuses, "note": "registry marks the name reserved"}
    return {"outcome": "registered", "statuses": statuses, "note": "domain object matches"}


def _rdap_404(doc: dict | None, body: bytes) -> dict:
    if doc is None and body.strip():
        return {"outcome": "unparsed", "note": "404 with a non-JSON body"}
    if doc and any(k in doc for k in ("ldhName", "unicodeName")):
        return {"outcome": "unparsed", "note": "404 carrying a domain object"}
    text = " ".join([str(doc.get("title", ""))] + _texts(doc.get("description", []))) if doc else ""
    if _has_marker(text, RESERVED_MARKERS):
        return {"outcome": "reserved", "note": f"404: {text[:120]}"}
    return {"outcome": "not_found", "note": "404 no record"}


def _texts(items: object) -> list[str]:
    """Flatten RDAP remark/description structures into strings."""
    if isinstance(items, str):
        return [items]
    out: list[str] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            out += [str(item.get("title", ""))] + _texts(item.get("description", []))
        else:
            out.append(str(item))
    return out


def _has_marker(text: str, patterns: list[re.Pattern]) -> bool:
    low = text.lower()
    return any(p.search(low) for p in patterns)


# ---------------------------------------------------------------------------------------------------------------
# WHOIS

def whois_lookup(domain: str, server: str, limiter: RateLimiter) -> dict:
    """Query a WHOIS server with retries on socket errors and throttling; return an observation dict."""
    obs: dict = {"server": server, "outcome": "error", "note": "not attempted"}
    for attempt in range(MAX_RETRIES + 1):
        limiter.wait(server)
        text = whois_raw(server, domain)
        outcome, note = parse_whois(text, domain)
        obs = {"server": server, "outcome": outcome, "note": note, "excerpt": (text or "")[:300]}
        if outcome not in ("error", "throttled") or attempt == MAX_RETRIES:
            break
        _sleep(backoff_seconds(attempt))
    return obs


def parse_whois(text: str | None, domain: str) -> tuple[str, str]:
    """Classify a WHOIS reply: registered / not_found / reserved / throttled / contradictory / unparsed / error."""
    if text is None:
        return "error", "no reply"
    head = _head_lines(text)
    if not head:
        return "unparsed", "empty reply"
    if any(_has_marker(line, WHOIS_THROTTLED) for line in head):
        return "throttled", "server refused or rate-limited the query"
    negative = next((line for line in head if _has_marker(line, WHOIS_NOT_FOUND)), None)
    strong = bool(WHOIS_STRONG.search(text) or WHOIS_STATUS_CONNECT.search(text))
    if negative and not strong:
        return "not_found", f"no-record reply: {negative[:80]}"
    if strong and not negative:
        return "registered", "registration record fields present"
    if strong and negative:
        return "contradictory", f"record fields and a no-record line ({negative[:60]})"
    if any(_has_marker(line, RESERVED_MARKERS) for line in head):
        return "reserved", "registry says reserved or not available"
    names = [m.group(1).lower().rstrip(".") for m in WHOIS_DOMAIN_FIELD.finditer(text)]
    if domain in names:
        return "registered", "domain field matches the query"
    return "unparsed", "no recognised record or no-record line"


def _head_lines(text: str) -> list[str]:
    """First non-empty, non-comment lines, lowercased: where verdict lines live, before disclaimers."""
    lines = [x.strip().lower() for x in text.splitlines()]
    lines = [x for x in lines if x and not x.startswith(("%", "#", ">>>"))]
    return lines[:WHOIS_HEAD_LINES]


# ---------------------------------------------------------------------------------------------------------------
# DNS

def dns_lookup(domain: str) -> dict:
    """NS lookup through public resolvers: delegated / nxdomain / empty / error."""
    answer = dnsquery.query_ns(domain, timeout=TIMEOUTS["dns"])
    return {"outcome": answer.outcome, "nameservers": answer.nameservers[:4], "resolver": answer.resolver,
            "note": answer.error}


def fingerprint_lookup(domain: str, nameservers: list[str]) -> dict:
    """A lookup through public resolvers, then classify the domain from its nameservers and addresses."""
    answer = dnsquery.query_a(domain, timeout=TIMEOUTS["dns"])
    if answer.outcome == "error":
        return {"outcome": "error", "note": answer.error or "A lookup failed"}
    return {"addresses": answer.addresses[:4], **classify_dns(nameservers, answer.addresses)}


def classify_dns(nameservers: list[str], addresses: list[str]) -> dict:
    """for_sale / parked from known sale and parking services, else active when it resolves, else none.

    Sale beats parking: a sale listing on a parking host is still for sale.
    """
    checks = (("for_sale", _zone_match(nameservers, SALE_NAMESERVERS)),
              ("for_sale", _host_match(addresses, SALE_HOSTS)),
              ("parked", _zone_match(nameservers, PARKING_NAMESERVERS)),
              ("parked", _host_match(addresses, PARKING_HOSTS)))
    for outcome, marker in checks:
        if marker:
            return {"outcome": outcome, "marker": marker}
    return {"outcome": "active" if addresses else "none"}


def _zone_match(nameservers: list[str], table: dict[str, str]) -> str | None:
    for ns in nameservers:
        host = ns.lower().rstrip(".")
        for zone, label in table.items():
            if host == zone or host.endswith("." + zone):
                return f"{label} (NS {host})"
    return None


def _host_match(addresses: list[str], table: dict[str, str]) -> str | None:
    for address in addresses:
        for key, label in table.items():
            if address == key or (key.endswith(".") and address.startswith(key)):
                return f"{label} ({address})"
    return None


# ---------------------------------------------------------------------------------------------------------------
# decision

def decide(domain: str, details: dict) -> tuple[str, str, str, str]:
    """Combine observations into (status, confidence, method, evidence). Pure; no network."""
    rdap, whois, dns = details.get("rdap", {}), details.get("whois", {}), details.get("dns", {})
    r_out, w_out, d_out = rdap.get("outcome"), whois.get("outcome"), dns.get("outcome")
    ns = ", ".join(dns.get("nameservers", [])[:2])
    if r_out == "registered":
        return "registered", "high", "rdap", f"RDAP {rdap.get('host')} returned the domain object"
    if r_out == "reserved":
        return "reserved", "high", "rdap", f"RDAP {rdap.get('host')}: {rdap.get('note')}"
    if w_out == "registered":
        return "registered", "high", "whois", f"WHOIS {whois.get('server')}: {whois.get('note')}"
    if w_out == "reserved":
        return "reserved", "medium", "whois", f"WHOIS {whois.get('server')}: {whois.get('note')}"
    if d_out == "delegated" and (r_out == "not_found" or w_out == "not_found"):
        return "registered", "medium", "dns", f"DNS delegated ({ns}) despite a registry no-record reply"
    if r_out == "not_found" and rdap.get("reliable_404"):
        return _available("rdap", f"RDAP 404 at {rdap.get('host')}", d_out)
    if w_out == "not_found":
        return _available("whois", f"WHOIS {whois.get('server')} {whois.get('note')}", d_out)
    if d_out == "delegated":
        return "registered", "medium", "dns", f"DNS delegated ({ns}); registry lookup inconclusive"
    if r_out == "not_found" and d_out == "nxdomain":
        return ("likely_available", "low", "rdap",
                f"RDAP 404 at {rdap.get('host')} (404 not verified there) and NXDOMAIN")
    return "unknown", "low", _unknown_method(details), _unknown_evidence(details)


def _available(method: str, evidence: str, dns_outcome: str | None) -> tuple[str, str, str, str]:
    if dns_outcome in ("nxdomain", "empty"):
        return "likely_available", "high", method, f"{evidence}; no DNS delegation"
    return "likely_available", "medium", method, f"{evidence}; DNS check failed"


def _unknown_method(details: dict) -> str:
    for method in ("rdap", "whois", "dns"):
        if details.get(method, {}).get("outcome") not in (None, "none"):
            return method
    return "dns"


def _unknown_evidence(details: dict) -> str:
    parts = []
    for method in ("rdap", "whois", "dns"):
        obs = details.get(method, {})
        if obs.get("outcome") not in (None, "none"):
            parts.append(f"{method} {obs.get('outcome')}{': ' + obs['note'] if obs.get('note') else ''}")
    return "; ".join(parts) or "no lookup method available for this TLD"


def refine_registered(status: str, confidence: str, method: str, evidence: str,
                      fingerprint: dict) -> tuple[str, str, str, str]:
    """Use the DNS fingerprint to split `registered` into active / parked / for sale.

    `registered_active` only means the domain points at a host that is not a known parking or sale service.
    Nothing reads the page, so confidence is low.
    """
    outcome = fingerprint.get("outcome")
    if outcome == "for_sale":
        return "for_sale", "medium", "dns", f"{evidence}; {fingerprint.get('marker')}"
    if outcome == "parked":
        return "registered_parked", "medium", "dns", f"{evidence}; {fingerprint.get('marker')}"
    if outcome == "active":
        first = (fingerprint.get("addresses") or ["?"])[0]
        return "registered_active", "low", method, f"{evidence}; points at {first}, no parking or sale fingerprint"
    return status, confidence, method, f"{evidence}; fingerprint: {outcome}"


# ---------------------------------------------------------------------------------------------------------------
# orchestration

def check_one(domain: str, limiter: RateLimiter, fingerprint_enabled: bool = True) -> DomainResult:
    """Run the full ladder for one normalized domain."""
    tld = domain.rsplit(".", 1)[1]
    details: dict = {"dns": dns_lookup(domain)}
    base = rdap_base(tld)
    details["rdap"] = rdap_lookup(domain, base, limiter) if base else {"outcome": "none", "note": "no RDAP"}
    if not _rdap_conclusive(details["rdap"]):
        server = whois_server(tld, limiter)
        details["whois"] = (whois_lookup(domain, server, limiter) if server
                            else {"outcome": "none", "note": "no WHOIS server"})
    status, confidence, method, evidence = decide(domain, details)
    if status == "registered" and fingerprint_enabled:
        details["fingerprint"] = fingerprint_lookup(domain, details["dns"].get("nameservers", []))
        status, confidence, method, evidence = refine_registered(status, confidence, method, evidence,
                                                                 details["fingerprint"])
    return DomainResult(domain, status, confidence, method, evidence, utc_now(), details)


def _rdap_conclusive(rdap: dict) -> bool:
    outcome = rdap.get("outcome")
    return outcome in ("registered", "reserved") or (outcome == "not_found" and rdap.get("reliable_404", False))


def _safe_check(domain: str, limiter: RateLimiter, fingerprint_enabled: bool) -> DomainResult:
    try:
        return check_one(domain, limiter, fingerprint_enabled)
    except Exception as exc:  # one bad domain must not sink the batch
        return DomainResult(domain, "unknown", "low", "dns", f"check failed: {type(exc).__name__}: {exc}",
                            utc_now(), {})


def check_domains(domains: list[str], conn: sqlite3.Connection | None = None, *, workers: int = 8,
                  max_age_hours: float = 72, fingerprint: bool = True) -> list[DomainResult]:
    """Check domains concurrently, reusing cached rows younger than max_age_hours. Order follows the input.

    Cached `unknown` rows are not reused: an unknown is a failed lookup, worth retrying.
    """
    normalized = [normalize_domain(raw) for raw in domains]
    cached = _load_cached(conn, max_age_hours) if conn is not None else {}
    todo = sorted({d for d in normalized if d and d not in cached})
    fresh: dict[str, DomainResult] = {}
    if todo:
        load_bootstrap()
        limiter = RateLimiter()
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for result in pool.map(lambda d: _safe_check(d, limiter, fingerprint), todo):
                fresh[result.domain] = result
        if conn is not None:
            _save(conn, list(fresh.values()))
    return [_pick(raw, norm, cached, fresh) for raw, norm in zip(domains, normalized)]


def _pick(raw: str, norm: str | None, cached: dict, fresh: dict) -> DomainResult:
    if norm is None:
        return DomainResult(raw, "unknown", "low", "dns", "not a valid domain name", utc_now(), {})
    return fresh.get(norm) or cached[norm]


# ---------------------------------------------------------------------------------------------------------------
# SQLite cache

def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the domain_check cache table if it does not exist."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS domain_check (
            domain TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            confidence TEXT NOT NULL,
            method TEXT NOT NULL,
            evidence TEXT NOT NULL,
            details_json TEXT NOT NULL DEFAULT '{}',
            checked_at TEXT NOT NULL
        )""")
    conn.commit()


def _load_cached(conn: sqlite3.Connection, max_age_hours: float) -> dict[str, DomainResult]:
    ensure_schema(conn)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    rows = conn.execute("SELECT domain, status, confidence, method, evidence, details_json, checked_at "
                        "FROM domain_check WHERE status != 'unknown'").fetchall()
    out: dict[str, DomainResult] = {}
    for row in rows:
        if _parse_time(row[6]) >= cutoff:
            out[row[0]] = DomainResult(row[0], row[1], row[2], row[3], row[4], row[6], json.loads(row[5] or "{}"))
    return out


def _parse_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _save(conn: sqlite3.Connection, results: list[DomainResult]) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO domain_check (domain, status, confidence, method, evidence, details_json, "
        "checked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(r.domain, r.status, r.confidence, r.method, r.evidence, json.dumps(r.details), r.checked_at)
         for r in results])
    conn.commit()


# ---------------------------------------------------------------------------------------------------------------
# variants and scoring

def name_label(name: str) -> str:
    """Lowercase ASCII with accents folded and everything but letters and digits removed."""
    folded = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]", "", folded.lower())


def _rule_tlds(rules: dict) -> tuple[list[str], set[str]]:
    excluded = {t.lower().lstrip(".") for t in rules.get("exclude_tlds") or []}
    tlds = [t.lower().lstrip(".") for t in rules.get("tlds") or ["com"]]
    return [t for t in dict.fromkeys(tlds) if t and t not in excluded], excluded


def domain_variants(name: str, rules: dict) -> list[tuple[str, str]]:
    """Domains to check for a name under the project's domain rules, as (domain, kind) pairs."""
    mode = rules.get("mode", "modifier_ok")
    label = name_label(name)
    if mode == "ignore" or not label:
        return []
    tlds, excluded = _rule_tlds(rules)
    if mode == "exact_com":
        tlds = [] if "com" in excluded else ["com"]
    out = [(f"{label}.{t}", "exact") for t in tlds]
    if mode in ("modifier_ok", "hacks_ok") and "com" not in excluded:
        out += [(f"{p}{label}.com", "prefix") for p in _labels(rules.get("prefixes"))]
        out += [(f"{label}{s}.com", "suffix") for s in _labels(rules.get("suffixes"))]
    if mode == "hacks_ok":
        hack_tlds = sorted(known_tlds() - excluded, key=lambda t: (-len(t), t))
        out += [(f"{label[:-len(t)]}.{t}", "hack") for t in hack_tlds
                if len(t) >= 2 and label.endswith(t) and len(label) - len(t) >= 2]
    seen: set[str] = set()
    return [(d, k) for d, k in out if normalize_domain(d) == d and not (d in seen or seen.add(d))]


def _labels(values: list[str] | None) -> list[str]:
    return [x for x in (name_label(v) for v in values or []) if x]


def classify_variant(domain: str, name: str, rules: dict) -> str | None:
    """Kind of a domain relative to a name: exact / prefix / suffix / hack, or None when unrelated."""
    label, _, tld = domain.partition(".")
    if label == name:
        return "exact"
    if label + tld == name:
        return "hack"
    if tld == "com" and any(label == p + name for p in _labels(rules.get("prefixes"))):
        return "prefix"
    if tld == "com" and any(label == name + s for s in _labels(rules.get("suffixes"))):
        return "suffix"
    return None


def infer_name(domains: list[str], rules: dict) -> str | None:
    """Recover the base name the variants were built from: the candidate that explains the most domains."""
    candidates: set[str] = set()
    labels = set()
    for domain in domains:
        label, _, tld = domain.partition(".")
        labels.add(label)
        candidates |= {label, label + tld}
        candidates |= {label[len(p):] for p in _labels(rules.get("prefixes")) if label.startswith(p)}
        candidates |= {label[:-len(s)] for s in _labels(rules.get("suffixes")) if label.endswith(s)}
    candidates.discard("")
    if not candidates:
        return None
    return max(candidates, key=lambda c: (sum(classify_variant(d, c, rules) is not None for d in domains),
                                          c in labels, len(c)))


def availability_score(results: list[DomainResult], rules: dict) -> int | None:
    """0..100 availability for one name's domain results under the rules; None when ignored or unknown."""
    mode = rules.get("mode", "modifier_ok")
    table = SCORE_TABLE.get(mode)
    if table is None or not results:
        return None
    _, excluded = _rule_tlds(rules)
    usable = [r for r in results if r.domain.rpartition(".")[2] not in excluded]
    name = infer_name([r.domain for r in usable], rules)
    scored = [(r, _score_key(r.domain, name, rules)) for r in usable] if name else []
    scored = [(r, key) for r, key in scored if key in table]
    if not scored or all(r.status == "unknown" for r, _ in scored):
        return None
    if mode == "exact_com":
        return _exact_com_score([r for r, key in scored if key == "exact_com"])
    budget = (rules.get("budget") or {}).get("acquire")
    return round(max(_points(r, key, table[key], budget) for r, key in scored))


def _score_key(domain: str, name: str, rules: dict) -> str | None:
    kind = classify_variant(domain, name, rules)
    if kind == "exact":
        return "exact_com" if domain.endswith(".com") else "exact_other"
    return kind


def _exact_com_score(results: list[DomainResult]) -> int | None:
    if not results or results[0].status == "unknown":
        return None
    result = results[0]
    if result.status != "likely_available":
        return 0
    return round(100 * CONFIDENCE_FACTOR.get(result.confidence, 0.7))


def _points(result: DomainResult, key: str, base: int, budget: float | None) -> float:
    """Points for one result: table base x TLD factor (exact non-.com only) x status x confidence."""
    status_factor = STATUS_FACTOR.get(result.status, 0.0)
    if result.status != "likely_available" and not budget:
        status_factor = 0.0
    tld = result.domain.rpartition(".")[2]
    tld_factor = TLD_FACTOR.get(tld, TLD_FACTOR_DEFAULT) if key == "exact_other" else 1.0
    return base * tld_factor * status_factor * CONFIDENCE_FACTOR.get(result.confidence, 0.7)


# ---------------------------------------------------------------------------------------------------------------
# CLI

def format_table(results: list[DomainResult]) -> str:
    """Plain-text table of results."""
    header = ("domain", "status", "conf", "method", "evidence")
    rows = [header] + [(r.domain, r.status, r.confidence, r.method, r.evidence) for r in results]
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    lines = ["  ".join(row[i].ljust(widths[i]) for i in range(4)) + "  " + row[4] for row in rows]
    lines.insert(1, "  ".join("-" * w for w in widths) + "  " + "-" * 8)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI: check domains and print a table (or JSON)."""
    parser = argparse.ArgumentParser(prog="coinage.domains", description="Check domain availability.")
    parser.add_argument("domains", nargs="+")
    parser.add_argument("--db", help="SQLite file used as the result cache")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--max-age-hours", type=float, default=72)
    parser.add_argument("--no-fingerprint", action="store_true",
                        help="skip the DNS fingerprint of registered domains")
    parser.add_argument("--json", action="store_true", help="print JSON instead of a table")
    args = parser.parse_args(argv)
    conn = sqlite3.connect(args.db) if args.db else None
    if conn is not None:
        ensure_schema(conn)
    results = check_domains(args.domains, conn, workers=args.workers, max_age_hours=args.max_age_hours,
                            fingerprint=not args.no_fingerprint)
    print(json.dumps([asdict(r) for r in results], indent=2) if args.json else format_table(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
