"""
logsync.py — Anti-entropy sync engine for the logstream (RFC 004 step 0)

Pull-based convergence between palace replicas: diff version vectors, pull
missing per-origin op ranges (artifacts first, so referenced ids never
dangle), fold with the idempotent apply primitives. Each replica pulls from
its peers; two replicas pulling from each other converge without any push
path or coordinator.

Transport for the pilot rides the RFC 004 transport seam's `request` shape over
plain HTTPS (Tailscale or any mutually-reachable network) using the peer's
hub bearer token. Peers are configured in ``peers.json`` in the palace dir:

    {
      "peers": [
        {"name": "windows", "url": "https://host.example.ts.net", "token": "..."}
      ]
    }

This module lives ABOVE the RFC 004 transport seam (mempalace/transport.py):
peers come from the transport's membership snapshot and every wire call goes
through its ``request``. Swapping the link (HTTPS bearer today, MeshGuard
next) never touches the sync logic here.
"""

import logging
import time

from .logstream import MAX_ORIGIN_SEQ
from .transport import (
    PEERS_FILENAME,  # noqa: F401 — re-exported for existing importers
    ReplyTooLarge,
    TransportError,
    get_transport,
    http_request,
    load_peers,
)

logger = logging.getLogger("mempalace.logsync")

_PULL_BATCH = 500
# Pages pulled per origin in one round. A peer whose vector keeps promising
# more cannot hold the round open for ever; the next round carries on.
_MAX_BATCHES_PER_ORIGIN = 200

# A round's whole budget against one peer (xreview round 1 on PR 714): the
# page cap alone bounds one origin, not a vector naming thousands of them or
# a page of events that each name many artifacts. Every request counts; a
# round that spends the budget stops cleanly and the next one carries on from
# the local vector, since every apply is idempotent.
_MAX_ORIGINS_PER_ROUND = 1024
_MAX_REQUESTS_PER_ROUND = 2000
# And a wall clock per peer per round, checked before each request: an
# admission budget, not a hard maximum. A request admitted before it runs
# out finishes under its own transport deadline, and a status line or
# headers trickled by the peer have no aggregate deadline at all.
_MAX_ROUND_SECONDS = 900

# Per endpoint reply limits (bytes, JSON values). A vector of 1024 origins
# with profiles is well under 4 MiB. One artifact is at most 4 MiB of text
# (at most ~6x that JSON-escaped) and 64 KiB of metadata (at most ~33 000
# values). A page is asked for ``limit`` events; a page a legit peer cannot
# fit under its caps is asked for again with half the limit, down to one
# event, and one event always fits: 256 KiB body, 64 KiB metadata and at most
# MAX_ARTIFACT_IDS artifact ids (tests/test_logstream_sync_hardening.py,
# TestLegitRecordsFitTheCaps, builds the worst local record of each).
_ENDPOINT_LIMITS = {
    "/sync/version_vector": (4 * 1024 * 1024, 50_000),
    "/sync/artifact": (32 * 1024 * 1024, 50_000),
    "/sync/ops": (32 * 1024 * 1024, 200_000),
}


def _sequence(value, what: str, url: str) -> int:
    """A sequence number a peer reported, or ``SyncPeerError`` naming it.

    The version vector and every served op come from the peer, so a value
    that is not a non-negative JSON-safe integer is the peer's fault, not a
    local one; it is reported for that peer and never compared.
    """
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_ORIGIN_SEQ:
        raise SyncPeerError(f"{url}: {what} is {value!r}, not a sequence number")
    return value


# Historical names, kept so existing importers (replica_sync, CLI, tests)
# keep working: the error class moved below the seam with the wire code.
SyncPeerError = TransportError
__all__ = ["PEERS_FILENAME", "SyncPeerError", "load_peers", "sync_all", "sync_with_peer"]


def _peer_get(base_url: str, token: str, path: str, params: dict = None) -> dict:
    """Compat shim for raw url+token callers (replica_sync, CLI --peer)."""
    max_bytes, max_values = _ENDPOINT_LIMITS.get(path, (None, None))
    return http_request(base_url, token, path, params, max_bytes=max_bytes, max_values=max_values)


class _RoundBudget:
    """Requests and wall clock one round may spend against one peer."""

    def __init__(self):
        self.requests = 0
        self.deadline = time.monotonic() + _MAX_ROUND_SECONDS
        self.exhausted = False

    def spend(self) -> bool:
        """Count one request; False (and ``exhausted``) once the budget is spent."""
        if self.requests >= _MAX_REQUESTS_PER_ROUND or time.monotonic() > self.deadline:
            self.exhausted = True
            return False
        self.requests += 1
        return True


def _remote_vector(remote, url: str) -> dict:
    """The peer's version vector, checked for shape and size."""
    if not isinstance(remote, dict):
        raise SyncPeerError(f"{url}: /sync/version_vector did not answer with an object")
    # Absent means an empty mesh; present must be an object, even when falsy.
    vector = remote.get("version_vector", {})
    if not isinstance(vector, dict):
        raise SyncPeerError(f"{url}: version_vector is not an object")
    if len(vector) > _MAX_ORIGINS_PER_ROUND:
        raise SyncPeerError(
            f"{url}: version_vector names {len(vector)} origins; "
            f"at most {_MAX_ORIGINS_PER_ROUND} are pulled"
        )
    return vector


def _fetch_missing_artifacts(ls, url, token, event, artifact_ids, budget) -> int:
    """Fetch and store the artifacts ``event`` names that are not here yet.

    One at a time against the budget. A fetched artifact is stored, so a
    round that runs out part-way through leaves fewer for the next: an event
    that names more than one round's budget still lands, over rounds. Each
    answer must carry the id asked for. Returns how many were stored.
    """
    stored = 0
    for artifact_id in [a for a in artifact_ids if not ls.has_artifact(a)]:
        if not budget.spend():
            return stored
        answer = _peer_get(url, token, "/sync/artifact", {"id": artifact_id})
        artifact = answer.get("artifact") if isinstance(answer, dict) else None
        if not isinstance(artifact, dict) or not artifact:
            raise SyncPeerError(
                f"{url}: peer served event {event.get('id')!r} but not its artifact {artifact_id!r}"
            )
        if artifact.get("id") != artifact_id:
            raise SyncPeerError(
                f"{url}: /sync/artifact for {artifact_id!r} answered for "
                f"artifact {artifact.get('id')!r}"
            )
        if ls.apply_remote_artifact(artifact):
            stored += 1
    return stored


def sync_with_peer(ls, url: str, token: str = "") -> dict:
    """One anti-entropy round against one peer. Returns pull stats.

    Never partially applies an event: artifacts are fetched and folded
    before the event that references them, and every apply is idempotent,
    so a crash mid-round just means the next round re-pulls the tail.
    """
    budget = _RoundBudget()
    if budget.spend():
        remote = _peer_get(url, token, "/sync/version_vector")
        remote_vector = _remote_vector(remote, url)
    else:
        # Not admitted: the round asks the peer nothing and reports it.
        remote, remote_vector = {}, {}
    remote_replica = remote.get("replica_id", "?")
    local_vector = ls.version_vector()

    pulled_events = 0
    pulled_artifacts = 0
    per_origin = {}

    for origin, remote_top in remote_vector.items():
        if not isinstance(origin, str) or not origin:
            raise SyncPeerError(f"{url}: version_vector names an origin {origin!r}")
        remote_top = _sequence(remote_top, f"version_vector[{origin!r}]", url)
        if origin == ls.replica_id:
            continue  # nobody knows more of our own ops than we do
        after = local_vector.get(origin, 0)
        origin_pulled = 0
        batches = 0
        limit = _PULL_BATCH
        while after < remote_top and batches < _MAX_BATCHES_PER_ORIGIN:
            if not budget.spend():
                break
            batches += 1
            try:
                page = _peer_get(
                    url,
                    token,
                    "/sync/ops",
                    {"origin": origin, "after": after, "limit": limit},
                )
            except ReplyTooLarge:
                if limit == 1:
                    raise
                limit = max(1, limit // 2)
                continue
            batch = page.get("events") if isinstance(page, dict) else None
            if not isinstance(batch, list):
                raise SyncPeerError(f"{url}: /sync/ops did not answer with an events list")
            if len(batch) > limit:
                raise SyncPeerError(
                    f"{url}: /sync/ops served {len(batch)} events, more than the {limit} asked for"
                )
            if not batch:
                break  # peer's vector promised more than it served; stop cleanly
            for event in batch:
                if not isinstance(event, dict):
                    raise SyncPeerError(f"{url}: /sync/ops served an event that is not an object")
                # A page is asked for ops after ``after`` and must move past
                # it, or a peer that keeps serving the same page would hold
                # this round, and every peer behind it, for ever.
                seq = event.get("origin_seq")
                if isinstance(seq, bool) or not isinstance(seq, int) or seq <= after:
                    raise SyncPeerError(
                        f"{url}: /sync/ops for {origin!r} after {after} served origin_seq {seq!r}"
                    )
                # Every check the apply makes, before any artifact is asked
                # for: an event that will be refused costs no request and
                # stores nothing. None is our own op echoed back.
                checked = ls.check_remote_event(event, expected_origin=origin)
                artifact_ids = checked[-1] if checked is not None else []
                pulled_artifacts += _fetch_missing_artifacts(
                    ls, url, token, event, artifact_ids, budget
                )
                if budget.exhausted:
                    break
                if ls.apply_remote_event(event, expected_origin=origin):
                    pulled_events += 1
                    origin_pulled += 1
                after = seq
            if budget.exhausted:
                break
        if origin_pulled:
            per_origin[origin] = origin_pulled
        if budget.exhausted:
            logger.info(
                "logstream sync with %s: %d requests spent; the next round carries on",
                url,
                budget.requests,
            )
            break

    return {
        "peer_url": url,
        "peer_replica": remote_replica,
        "pulled_events": pulled_events,
        "pulled_artifacts": pulled_artifacts,
        "per_origin": per_origin,
        "budget_exhausted": budget.exhausted,
        # The peer's vector at round start — consumers (the /sync/peers
        # estate endpoint, PalaceMind's mesh view) compute drift from it.
        "remote_version_vector": remote_vector,
        # Node-profile advertisement riding the same fetch: the peer's own
        # self-description plus profiles it relays for origins it knows
        # (absent from pre-profile peers — consumers treat None as unknown).
        "remote_profile": remote.get("profile"),
        "remote_profiles": remote.get("profiles") or {},
    }


def sync_all(ls, palace_path: str, transport=None) -> list[dict]:
    """One round against every peer in the transport's membership snapshot;
    per-peer errors are reported, never raised — one dead peer must not
    block the others (R1: only convergence waits)."""
    transport = transport or get_transport(palace_path)
    results = []
    for peer in transport.peers():
        name = peer.get("name") or peer.get("url") or "?"
        try:
            stats = sync_with_peer(ls, peer["url"], peer.get("token", ""))
            stats["peer_name"] = name
            results.append(stats)
        except Exception as exc:
            # Anything a peer can provoke, a malformed reply included, is
            # that peer's error: the round goes on to the next one.
            logger.warning("logstream sync with %s failed: %s", name, exc)
            results.append({"peer_name": name, "peer_url": peer.get("url"), "error": str(exc)})
    return results
