"""
transport.py — The RFC 004 transport seam (Layer 1).

Layer 2 (anti-entropy sync of the logstream and, in step 2a, the memory
op-log) is allowed to see peers ONLY through this interface. Everything
about networks, addressing, keys, and which machines are awake lives
below the seam; nothing about merge semantics leaks down into it. The
full contract, from the RFC:

    self_id()                    stable ReplicaId of this node
    peers()                      membership snapshot
    request(peer, path, params)  one authenticated round-trip
    open_stream(peer, path)      long-lived tail, resumable by cursor
    on_presence_change(cb)       liveness deltas (R5)
    on_inbound(path, handler)    serve anti-entropy pulls

v1 ships the pull half — ``self_id``/``peers``/``request`` — because that
is all the shipping sync engine consumes. The push half raises
``NotImplementedError`` here and lands with the MeshGuard binding, where
SWIM membership supplies presence, the Ed25519 node identity IS the
ReplicaId (provenance and authentication as one fact), and membership in
the mesh replaces bearer tokens as the only ACL.

Two implementations are planned:

- :class:`HttpsBearerTransport` (this module, shipping): tailnet HTTPS
  with per-hub bearer tokens from ``peers.json``. Address discovery and
  channel encryption come from the tailnet; authorization is an
  app-layer token that a human must relay out-of-band for every edge —
  the N-squared-token model the MeshGuard transport retires.
- ``MeshGuardTransport`` (next): binds the meshguard daemon over its FFI.
  Selected via ``MEMPALACE_TRANSPORT=meshguard`` once it exists; the
  factory below is the single swap point, so Layer 2 never changes.
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from . import _net

PEERS_FILENAME = "peers.json"

_HTTP_TIMEOUT_S = 30


class TransportError(Exception):
    """A peer was unreachable or answered outside the protocol."""


class ReplyTooLarge(TransportError):
    """A reply passed the byte or object cap the caller set for it."""


def _http_timeout_s() -> float:
    """Per-request timeout for peer HTTP calls, env-tunable.

    The default suits logstream syncs (small pages), but a deep-offset
    snapshot page — Chroma's get(offset=N) scans N rows — behind a TLS
    proxy can legitimately exceed 30s on a large palace (first hit in
    production: a 31k-drawer bootstrap timing out at offset 27500). Set
    MEMPALACE_SYNC_HTTP_TIMEOUT to raise it for bootstrap pulls.
    """
    try:
        return float(os.environ.get("MEMPALACE_SYNC_HTTP_TIMEOUT", "") or _HTTP_TIMEOUT_S)
    except ValueError:
        return float(_HTTP_TIMEOUT_S)


def load_peers(palace_path: str) -> list[dict]:
    """Read peers.json; [] when absent. Malformed files fail loudly.

    peers.json is TRANSPORT configuration — addressing plus app-layer
    authorization — which is why it lives on this side of the seam.
    """
    path = Path(os.path.expanduser(palace_path)) / PEERS_FILENAME
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        peers = data["peers"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{path} is malformed: {exc}") from None
    if not isinstance(peers, list):
        raise ValueError(f"{path}: 'peers' must be a list")
    for peer in peers:
        if not isinstance(peer, dict) or not peer.get("url"):
            raise ValueError(f"{path}: every peer needs at least a 'url'")
    return peers


# Default limits for one reply; callers that know the endpoint pass tighter
# ones (logsync does). The byte cap bounds what is read, the value cap what
# JSON may build from it (``[[],[],...]`` or ``[0,0,...]`` cost tens of bytes
# of memory per 2-3 bytes on the wire), and the deadline how long the body may
# take: the socket timeout bounds each read, not their sum, so a peer that
# trickles a byte at a time would otherwise hold the caller for ever.
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
_MAX_RESPONSE_VALUES = 1_000_000
# A JSON string once its escape pairs are gone: one character class under a
# single repeat, which the regex engine runs without per-step state.
_BARE_STRING = re.compile(rb'"[^"]*"')
# The count blanks strings a window at a time, so the fragments ``sub``
# collects are bounded by the window, not by the reply.
_COUNT_WINDOW = 64 * 1024
_READ_CHUNK = 64 * 1024


def _open_peer(request, timeout, deadline):
    # The shared opener: a 3xx is refused, never followed, so the bearer
    # token is never re-sent to wherever a peer points (PR 712). The
    # deadline bounds every wait on the connection (Flow 164d75d9).
    return _net.urlopen(request, timeout=timeout, deadline=deadline)


def _read_bounded(response, url: str, max_bytes: int, deadline: float) -> bytes:
    """Read exactly the declared body, refusing it past ``max_bytes`` or ``deadline``.

    ``read1`` returns what one socket read brings, so the deadline is checked
    before and after every read however slowly the peer sends. A response
    from ``_net.urlopen(deadline=)`` also ends a read in progress at the
    deadline; over any other response a refusal can come up to one socket
    timeout after it. No read asks for a byte past ``Content-Length``, so
    only the declared body is consumed; bytes a peer sends beyond it are not
    read, and so not detected. A body that ends before its declared length,
    and a read that returns more than it was asked for, are refused.
    """
    # Only a body of declared length: a chunked reply reads its framing
    # (chunk-size lines, trailers) inside read1, where neither the deadline
    # nor the byte cap is checked. MemPalace's sync server always sends
    # Content-Length.
    headers = getattr(response, "headers", None) or {}
    if headers.get("Transfer-Encoding"):
        raise TransportError(f"{url}: reply has no Content-Length (chunked replies are refused)")
    try:
        declared = int(headers.get("Content-Length"))
    except (TypeError, ValueError):
        raise TransportError(f"{url}: reply has no Content-Length") from None
    if declared < 0:
        raise TransportError(f"{url}: reply has no Content-Length")
    if declared > max_bytes:
        raise ReplyTooLarge(f"{url}: reply declares {declared} bytes, more than {max_bytes} bytes")
    reader = getattr(response, "read1", None) or response.read
    chunks = []
    total = 0
    while total < declared:
        if time.monotonic() > deadline:
            raise TransportError(f"{url}: reply not complete within the deadline")
        asked = min(_READ_CHUNK, declared - total)
        chunk = reader(asked)
        if time.monotonic() > deadline:
            raise TransportError(f"{url}: reply not complete within the deadline")
        if not chunk:
            # read1 can return EOF without IncompleteRead: a short body that
            # happens to be valid JSON would otherwise pass as the reply.
            raise TransportError(
                f"{url}: reply ended after {total} of its declared {declared} bytes"
            )
        if len(chunk) > asked:
            raise ReplyTooLarge(f"{url}: a read returned more than the {asked} bytes asked for")
        total += len(chunk)
        chunks.append(chunk)
    return b"".join(chunks)


def _json_value_count(raw: bytes, limit: int) -> int:
    """An upper bound on the values a JSON document holds, before parsing it.

    Outside strings, every value but the first follows a comma or opens a
    container, so commas plus brackets plus braces plus one bound every
    array element, object member and nested container (up to about twice
    the true count: a container after a comma counts for both).

    Strings are blanked without a per-character matcher: valid JSON has no
    backslash outside a string, so dropping every ``\\\\`` pair and then every
    ``\\"`` pair, left to right as JSON reads escapes, leaves each remaining
    quote a real delimiter; ``"[^"]*"`` then blanks the strings in constant
    matcher state. An odd quote count is an unterminated string, refused as
    ``ValueError``.

    The blanking runs a window at a time: each window is extended to close
    any string it opens, so no string is split, and ``sub``'s fragment list
    is bounded by the window rather than the reply. A window so extended can
    exceed 64 KiB, but the extension is string content, which ``sub`` blanks
    as one match. Counting stops once it passes ``limit``; the escape-pair
    removal and the quote count before it still scan the whole reply.
    Memory is about two copies of the reply plus one window; time is linear.
    """
    bare = raw.replace(b"\\\\", b"").replace(b'\\"', b"")
    if bare.count(b'"') % 2:
        raise ValueError("unterminated string")
    view = memoryview(bare)
    count, start, end_of_reply = 1, 0, len(bare)
    while start < end_of_reply:
        end = min(start + _COUNT_WINDOW, end_of_reply)
        if bare.count(b'"', start, end) % 2:
            end = bare.index(b'"', end) + 1
        part = _BARE_STRING.sub(b"", view[start:end])
        count += part.count(b",") + part.count(b"[") + part.count(b"{")
        if count > limit:
            return count
        start = end
    return count


def _loads_bounded(raw: bytes, url: str, max_values: int):
    if _json_value_count(raw, max_values) > max_values:
        raise ReplyTooLarge(f"{url}: reply holds more than {max_values} JSON values")
    return json.loads(raw.decode("utf-8"))


def http_request(
    base_url: str,
    token: str,
    path: str,
    params: dict = None,
    *,
    max_bytes: Optional[int] = None,
    max_values: Optional[int] = None,
    deadline_s: Optional[float] = None,
) -> dict:
    """The HTTPS wire primitive: one bearer-authenticated GET, JSON back.

    ``max_bytes`` / ``max_values`` / ``deadline_s`` bound the reply (see the
    module limits above for the defaults). The deadline runs from the call
    and covers the whole exchange through ``_net.urlopen(deadline=)``:
    connecting, the TLS handshake, the status line and headers (however many
    ``100 Continue`` blocks a peer sends before them) and the body. Each wait
    is at most the socket timeout and never past the deadline. Name
    resolution is not bounded by it.
    """
    url = base_url.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    timeout = _http_timeout_s()
    deadline = time.monotonic() + (deadline_s if deadline_s is not None else 4 * timeout)
    try:
        with _open_peer(request, timeout, deadline) as response:
            raw = _read_bounded(
                response, url, max_bytes if max_bytes is not None else _MAX_RESPONSE_BYTES, deadline
            )
        return _loads_bounded(
            raw, url, max_values if max_values is not None else _MAX_RESPONSE_VALUES
        )
    except TransportError:
        raise
    except urllib.error.HTTPError as exc:
        # A 3xx refused by _net, or any error status: the error owns the
        # response and its socket, and the TransportError keeps it as its
        # __context__, so close it here rather than when it is collected.
        exc.close()
        raise TransportError(f"{url}: {exc}") from None
    except (urllib.error.URLError, OSError, ValueError, RecursionError) as exc:
        raise TransportError(f"{url}: {exc}") from None


class Transport(ABC):
    """The seam. Layer 2 holds one of these and nothing else network-shaped."""

    @abstractmethod
    def self_id(self) -> str:
        """Stable ReplicaId of this node."""

    @abstractmethod
    def peers(self) -> list[dict]:
        """Current membership snapshot. Each peer dict carries at least
        ``name``; transport-specific addressing fields are opaque to
        Layer 2, which only ever hands the dict back to :meth:`request`."""

    @abstractmethod
    def request(self, peer: dict, path: str, params: Optional[dict] = None) -> dict:
        """One authenticated round-trip to ``peer``. Raises TransportError."""

    # ── Push half — defined by the contract, lands with MeshGuard ────────

    def open_stream(self, peer: dict, path: str):
        raise NotImplementedError("open_stream lands with the MeshGuard transport binding")

    def on_presence_change(self, callback):
        raise NotImplementedError("presence lands with the MeshGuard transport binding")

    def on_inbound(self, path: str, handler):
        raise NotImplementedError("inbound serving lands with the MeshGuard transport binding")


class HttpsBearerTransport(Transport):
    """Shipping transport: tailnet HTTPS + peers.json bearer tokens."""

    def __init__(self, palace_path: str):
        self._palace_path = palace_path

    def self_id(self) -> str:
        from .replica import get_replica_id

        return get_replica_id(self._palace_path)

    def peers(self) -> list[dict]:
        return load_peers(self._palace_path)

    def request(self, peer: dict, path: str, params: Optional[dict] = None) -> dict:
        return http_request(peer["url"], peer.get("token", ""), path, params)


def get_transport(palace_path: str) -> Transport:
    """The single swap point (MEMPALACE_TRANSPORT; default https).

    ``meshguard`` is reserved: selecting it before the binding lands
    fails loudly rather than silently degrading to bearer tokens —
    a user who asked for mesh-identity auth must never unknowingly
    run on the token model.
    """
    selected = (os.environ.get("MEMPALACE_TRANSPORT") or "https").strip().lower()
    if selected == "https":
        return HttpsBearerTransport(palace_path)
    if selected == "meshguard":
        raise NotImplementedError(
            "MEMPALACE_TRANSPORT=meshguard is reserved for the MeshGuard binding "
            "(RFC 004 transport seam); it has not shipped yet"
        )
    raise ValueError(f"unknown MEMPALACE_TRANSPORT {selected!r} (expected: https, meshguard)")
