"""Minimal standard-library DNS client: asks a public resolver for a domain's NS records over UDP.

Only what the domain engine needs: one question, NS type, parse the header and the answer section.
"""

from __future__ import annotations

import random
import socket
import struct
from dataclasses import dataclass, field

RESOLVERS = ("1.1.1.1", "8.8.8.8")
TYPE_NS = 2
CLASS_IN = 1
RCODE_NOERROR = 0
RCODE_NXDOMAIN = 3


@dataclass
class DnsAnswer:
    """Outcome of an NS lookup: delegated, nxdomain, empty, or error."""

    outcome: str
    rcode: int | None = None
    nameservers: list[str] = field(default_factory=list)
    resolver: str = ""
    error: str = ""


def build_query(domain: str, qtype: int = TYPE_NS, query_id: int | None = None) -> bytes:
    """Build a recursive DNS query packet for one question."""
    qid = random.randint(0, 0xFFFF) if query_id is None else query_id
    header = struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0)
    return header + encode_name(domain) + struct.pack(">HH", qtype, CLASS_IN)


def encode_name(domain: str) -> bytes:
    """Encode a dotted name as DNS labels."""
    out = b""
    for label in domain.strip(".").split("."):
        raw = label.encode("idna") if not label.isascii() else label.encode("ascii")
        if not 0 < len(raw) < 64:
            raise ValueError(f"bad DNS label in {domain!r}")
        out += bytes([len(raw)]) + raw
    return out + b"\x00"


def read_name(packet: bytes, offset: int) -> tuple[str, int]:
    """Read a possibly compressed name; return it and the offset just past it in the original stream."""
    labels: list[str] = []
    end = None
    jumps = 0
    while True:
        if offset >= len(packet):
            raise ValueError("truncated name")
        length = packet[offset]
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(packet) or jumps > 20:
                raise ValueError("bad compression pointer")
            if end is None:
                end = offset + 2
            offset = ((length & 0x3F) << 8) | packet[offset + 1]
            jumps += 1
            continue
        if length == 0:
            return ".".join(labels), (end if end is not None else offset + 1)
        labels.append(packet[offset + 1:offset + 1 + length].decode("ascii", "replace"))
        offset += 1 + length


def parse_response(packet: bytes, query_id: int | None = None) -> DnsAnswer:
    """Parse a response into an outcome. NS records in the answer section mean delegated."""
    if len(packet) < 12:
        return DnsAnswer("error", error="short packet")
    qid, flags, qdcount, ancount, _, _ = struct.unpack(">HHHHHH", packet[:12])
    if query_id is not None and qid != query_id:
        return DnsAnswer("error", error="id mismatch")
    rcode = flags & 0x000F
    if rcode == RCODE_NXDOMAIN:
        return DnsAnswer("nxdomain", rcode=rcode)
    if rcode != RCODE_NOERROR:
        return DnsAnswer("error", rcode=rcode, error=f"rcode {rcode}")
    try:
        nameservers = _answer_nameservers(packet, qdcount, ancount)
    except (ValueError, struct.error) as exc:
        return DnsAnswer("error", rcode=rcode, error=f"parse: {exc}")
    return DnsAnswer("delegated" if nameservers else "empty", rcode=rcode, nameservers=nameservers)


def _answer_nameservers(packet: bytes, qdcount: int, ancount: int) -> list[str]:
    """Walk the question and answer sections and collect NS targets."""
    offset = 12
    for _ in range(qdcount):
        _, offset = read_name(packet, offset)
        offset += 4
    found: list[str] = []
    for _ in range(ancount):
        _, offset = read_name(packet, offset)
        rtype, _, _, rdlength = struct.unpack(">HHIH", packet[offset:offset + 10])
        offset += 10
        if rtype == TYPE_NS:
            target, _ = read_name(packet, offset)
            found.append(target.lower())
        offset += rdlength
    return found


def query_ns(domain: str, resolvers: tuple[str, ...] = RESOLVERS, timeout: float = 3.0) -> DnsAnswer:
    """Ask each resolver in turn for NS records; return the first parseable answer."""
    last = DnsAnswer("error", error="no resolvers")
    for resolver in resolvers:
        last = _ask(domain, resolver, timeout)
        if last.outcome != "error":
            return last
    return last


def _ask(domain: str, resolver: str, timeout: float) -> DnsAnswer:
    """Send one UDP query to one resolver."""
    qid = random.randint(0, 0xFFFF)
    try:
        packet = build_query(domain, TYPE_NS, qid)
    except (ValueError, UnicodeError) as exc:
        return DnsAnswer("error", resolver=resolver, error=str(exc))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(packet, (resolver, 53))
            data, _ = sock.recvfrom(4096)
    except OSError as exc:
        return DnsAnswer("error", resolver=resolver, error=type(exc).__name__)
    answer = parse_response(data, qid)
    answer.resolver = resolver
    return answer
