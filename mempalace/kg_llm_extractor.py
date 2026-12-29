"""LLM-based triple extractor for the async KG worker.

Produces ``(subject, predicate, object)`` triples from drawer text by
calling an OpenAI-compatible chat-completions endpoint (llama-server,
Ollama, vLLM, etc.). Pure module — no DB, no AGE imports — so it can
be unit-tested with a mocked ``httpx.AsyncClient``.

The extraction prompt template lives in ``PROMPT_TEMPLATE`` below and
mirrors the spec at ``docs/specs/kg-triple-extraction.md`` lines 87-102.

The function returns ``[]`` on any parse failure; the worker decides
retry policy. Validation drops triples where subject == object, the
predicate is empty, or either endpoint is a meta-stopword.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger("mempalace.kg_llm_extractor")


PROMPT_TEMPLATE = (
    "Extract structured facts from this text as JSON triples.\n"
    'Each triple: {"subject": "...", "predicate": "...", "object": "..."}\n'
    "\n"
    "Rules:\n"
    "- subject and object are entity names (people, projects, tools, concepts)\n"
    "- predicate is a lowercase verb phrase "
    "(works_on, depends_on, created_by, migrated_from, etc.)\n"
    "- Only extract facts explicitly stated, not inferred\n"
    "- Skip meta-observations about the conversation itself\n"
    "- Maximum 10 triples per text\n"
    "\n"
    "Text:\n"
    "{document}\n"
    "\n"
    "Triples (JSON array):"
)


STOPWORDS: frozenset[str] = frozenset(
    {
        "it",
        "this",
        "that",
        "they",
        "the",
        "a",
        "an",
        "user",
        "agent",
        "system",
        "you",
        "i",
        "we",
        "me",
        "us",
        "them",
        "he",
        "she",
        "one",
        "none",
    }
)


MAX_TRIPLES = 10
TEXT_TAIL_LIMIT = 6000


@dataclass
class Triple:
    subject: str
    predicate: str
    object: str
    valid_from: Optional[str] = None
    extra: dict = field(default_factory=dict)


def _normalize_predicate(raw: str) -> str:
    """Lowercase + snake_case the predicate string.

    LLMs frequently emit ``works on``, ``Works On``, ``works-on``. We
    canonicalize at write time so the same logical relationship doesn't
    fan out across edge labels.
    """
    return raw.strip().lower().replace(" ", "_").replace("-", "_")


def _truncate(text: str, limit: int = TEXT_TAIL_LIMIT) -> str:
    """Keep the trailing ``limit`` characters of ``text``.

    Drawers can be very long (session transcripts). Recency carries more
    structured facts than the front of the transcript, so we tail-truncate.
    """
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[-limit:]


_ARRAY_KEYS = ("triples", "facts", "result", "results", "data")
_NAMED_KEYS = _ARRAY_KEYS[:2]  # these say what an empty list under them is a list of
_DECODER = json.JSONDecoder()
_BRACKET_RE = re.compile(r"[\[{]")
_OBJECT_START_RE = re.compile(r'\{\s*["}]')
_LIST_FIRST_RE = re.compile(r'\{\s*"(' + "|".join(_ARRAY_KEYS) + r')"\s*:\s*(?=\[)')
_FENCE_OPEN_RE = re.compile(r"```\w*\Z")


def _json_at(s: str, i: int) -> tuple[Any, int]:
    """The JSON value that starts at ``i`` and where it ends; ``(None, -1)`` when none does."""
    try:
        return _DECODER.raw_decode(s, i)
    except (ValueError, RecursionError):
        return None, -1


def _list_of_triples(items: list, says_none: bool) -> Optional[list]:
    """``items`` when they can be the answer: an object is among them, or there are none and the reply
    ``says_none``. A list of anything else (``[503]``) is not one."""
    return items if (says_none if not items else any(isinstance(i, dict) for i in items)) else None


def _answer_in(value: Any, alone: bool) -> Optional[list]:
    """The list of triples ``value`` is: an array, an object with one under a usual key, or a lone triple. An
    empty one only when the reply gives it as its answer: ``value`` stands ``alone`` in it, or the list is under a
    key that names it; never beside an error."""
    if isinstance(value, dict):
        for key in _ARRAY_KEYS:
            if isinstance(value.get(key), list):
                says_none = (alone or key in _NAMED_KEYS) and not value.get("error")
                return _list_of_triples(value[key], says_none)
        single = {k: value.get(k) for k in ("subject", "predicate", "object")}
        return [single] if all(isinstance(v, str) for v in single.values()) else None
    return _list_of_triples(value, alone) if isinstance(value, list) else None


def _alone(raw: str, start: int, end: int) -> bool:
    """Whether ``raw[start:end]`` is the whole reply, or all that a code fence in it holds."""
    before, after = raw[:start].rstrip(), raw[end:].lstrip()
    if _FENCE_OPEN_RE.search(before[-20:]):
        return not after or after.startswith("```")
    return not before and not after


def _reply_items(raw: Optional[str]) -> Optional[list]:
    """The items of the answer a reply holds, prose or a code fence around it or not; None: it holds none.

    An answer is a whole JSON value. In a value that is cut off, a list further in says nothing about the triples
    (``{"analysis": [], "triples": [{"subj``), so the search ends there. One case is kept: an object that begins
    with the list of triples, that list whole, whatever is wrong behind it. An empty list in prose is no answer
    (``Temporarily unavailable []``), since taking it for one deletes the drawer's edges.
    """
    raw = (raw or "").strip()
    i = 0
    while True:
        bracket = _BRACKET_RE.search(raw, i)
        if bracket is None:
            return None
        i = bracket.start()
        value, end = _json_at(raw, i)
        if end < 0:
            if raw[i] == "{" and not _OBJECT_START_RE.match(raw, i):
                i += 1  # a brace in prose
                continue
            lead = _LIST_FIRST_RE.match(raw, i)
            value, end = _json_at(raw, lead.end()) if lead else (None, -1)
            if end < 0:
                return None
            says_none = lead.group(1) in _NAMED_KEYS and not raw[end:].strip(" \n\r\t,}")
            return _list_of_triples(value, says_none)
        items = _answer_in(value, _alone(raw, i, end))
        if items is not None:
            return items
        i = end


def is_triple_reply(raw: Optional[str]) -> bool:
    """Whether the reply holds an answer: a JSON array of objects, an object with one under a usual key, or a lone
    triple. An empty array is an answer (no facts) when it is the whole reply, all a code fence holds, or under
    ``triples`` or ``facts``. Prose, with an empty array in it or not, an error object or a cut-off reply is not."""
    return _reply_items(raw) is not None


def _parse_json_blob(raw: str) -> list[dict]:
    """The dicts of the answer the LLM's response holds (:func:`_reply_items`); ``[]`` when it holds none."""
    items = _reply_items(raw)
    if items is None:
        logger.debug("no answer found in LLM response: %r", (raw or "")[:200])
        return []
    return [item for item in items if isinstance(item, dict)]


# The AGE dollar-quote tag the cypher wrapper uses to delimit the outer
# SQL literal (see mempalace.knowledge_graph_age._AGE_DQ_TAG). When a
# triple's text contains this verbatim string — common for drawers that
# index palace-daemon / mempalace source itself, where ``_AGE_DQ_TAG =
# "mp_age_q"`` appears as a code literal — ``_cypher_literal`` would
# reject it at write time as a defense-in-depth measure (#313). We
# neutralize the collision here at the boundary where the LLM hands
# triples back, replacing the substring with a marker that preserves
# entity-name semantics while breaking the wrapper-boundary risk.
_AGE_DQ_TAG_LITERAL = "mp_age_q"
_AGE_DQ_TAG_PLACEHOLDER = "MP_AGE_Q_LIT"


def _strip_age_dq_tag(value: str) -> str:
    """Replace the AGE dollar-quote tag substring with a safe placeholder."""
    if _AGE_DQ_TAG_LITERAL in value:
        return value.replace(_AGE_DQ_TAG_LITERAL, _AGE_DQ_TAG_PLACEHOLDER)
    return value


# What Postgres refuses in any text: NUL, and a surrogate, which has no UTF-8 form. A write that carries one fails
# every time.
_UNSTORABLE_RE = re.compile("[\x00\ud800-\udfff]")


def _validate(item: dict) -> Optional[Triple]:
    """Coerce a raw dict to a Triple, or return ``None`` if invalid."""
    subject = item.get("subject")
    predicate = item.get("predicate")
    object_ = item.get("object")
    if not (isinstance(subject, str) and isinstance(predicate, str) and isinstance(object_, str)):
        return None

    subject = subject.strip()
    object_ = object_.strip()
    predicate = _normalize_predicate(predicate)

    if not subject or not object_ or not predicate:
        return None
    if any(_UNSTORABLE_RE.search(v) for v in (subject, predicate, object_)):
        return None
    if subject.lower() == object_.lower():
        return None
    if subject.lower() in STOPWORDS or object_.lower() in STOPWORDS:
        return None

    # #313: triples indexing the palace's own source surface ``mp_age_q``
    # as content. Left raw, ``_cypher_literal`` rejects them at the
    # outer SQL boundary. Rewrite the substring here so the boundary
    # cypher wrapping ($mp_age_q$ ... $mp_age_q$) stays unambiguous.
    subject = _strip_age_dq_tag(subject)
    predicate = _strip_age_dq_tag(predicate)
    object_ = _strip_age_dq_tag(object_)

    valid_from = item.get("valid_from")
    if not isinstance(valid_from, str) or _UNSTORABLE_RE.search(valid_from):
        valid_from = None

    return Triple(
        subject=subject,
        predicate=predicate,
        object=object_,
        valid_from=valid_from,
    )


_DOCUMENT_PLACEHOLDER = "{document}"


def _build_messages(document: str) -> list[dict]:
    # PROMPT_TEMPLATE contains literal ``{"subject": ...}`` braces, which
    # collide with ``str.format``. Use a single targeted substitution so
    # the JSON-shape examples stay untouched.
    prompt = PROMPT_TEMPLATE.replace(_DOCUMENT_PLACEHOLDER, _truncate(document))
    return [{"role": "user", "content": prompt}]


def _extract_assistant_content(payload: Any) -> str:
    """Pull the message content out of an OpenAI-compatible response.

    llama-server, Ollama, and vLLM all return
    ``{"choices": [{"message": {"content": "..."}}]}``.
    """
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content", "")
    return content if isinstance(content, str) else ""


async def extract_triples_or_none(
    client: Any,
    endpoint: str,
    model: str,
    drawer_text: str,
    *,
    timeout: float = 60.0,
    use_response_format: bool = True,
) -> Optional[list[Triple]]:
    """Call the LLM and parse out validated triples.

    Args:
        client: An ``httpx.AsyncClient`` (or any object exposing a
            compatible async ``post`` method — useful for tests).
        endpoint: Base URL of the OpenAI-compatible server (e.g.
            ``http://familiar:11436``). The function appends
            ``/v1/chat/completions`` if the path isn't already present.
        model: Model alias (e.g. ``phi-4-mini``).
        drawer_text: Raw drawer document. Tail-truncated to the last
            ``TEXT_TAIL_LIMIT`` characters before prompting.
        timeout: Per-request timeout in seconds.
        use_response_format: First try ``response_format={"type":"json_object"}``
            for structured output (llama-server supports this via GBNF);
            on 4xx/5xx for that field, retry without it and fall back to
            regex parsing.

    Returns ``[]`` when there is nothing to extract from or the model
    answered with no valid triple, and ``None`` when there is no answer to
    go by (network, HTTP status, a reply holding no JSON array): the caller
    replaces a drawer's edges on the first and keeps them on the second.
    Never raises.
    """
    if not drawer_text or not drawer_text.strip():
        return []
    if not endpoint:
        return None

    url = endpoint.rstrip("/")
    if not url.endswith("/chat/completions"):
        if "/v1" not in url:
            url = url + "/v1/chat/completions"
        else:
            url = url + "/chat/completions"

    messages = _build_messages(drawer_text)
    base_payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 1024,
    }

    async def _post(payload: dict):
        return await client.post(url, json=payload, timeout=timeout)

    payload = dict(base_payload)
    if use_response_format:
        payload["response_format"] = {"type": "json_object"}

    try:
        resp = await _post(payload)
    except Exception as e:  # noqa: BLE001
        logger.warning("LLM request failed: %s", e)
        return None

    status = getattr(resp, "status_code", 500)
    # Only retry without response_format on the two status codes that
    # actually mean "I don't know that param" — 400 Bad Request and
    # 422 Unprocessable Entity. Retrying on 5xx (server overload,
    # backend down) without response_format just hammers a struggling
    # server and rarely succeeds.
    if status in (400, 422) and use_response_format:
        try:
            resp = await _post(base_payload)
            status = getattr(resp, "status_code", 500)
        except Exception as e:  # noqa: BLE001
            logger.warning("LLM retry without response_format failed: %s", e)
            return None

    if status >= 400:
        body_snippet = ""
        try:
            body_snippet = resp.text[:200] if isinstance(getattr(resp, "text", None), str) else ""
        except Exception:  # noqa: BLE001
            pass
        logger.warning("LLM returned HTTP %s: %s", status, body_snippet)
        return None

    try:
        payload_json = resp.json()
    except Exception as e:  # noqa: BLE001
        logger.warning("LLM response not JSON: %s", e)
        return None

    content = _extract_assistant_content(payload_json)
    if not is_triple_reply(content):
        return None
    raw_items = _parse_json_blob(content)

    triples: list[Triple] = []
    for item in raw_items:
        triple = _validate(item)
        if triple is not None:
            triples.append(triple)
        if len(triples) >= MAX_TRIPLES:
            break

    return triples


async def extract_triples(
    client: Any,
    endpoint: str,
    model: str,
    drawer_text: str,
    *,
    timeout: float = 60.0,
    use_response_format: bool = True,
) -> list[Triple]:
    """:func:`extract_triples_or_none`, with ``[]`` for a failed call too."""
    triples = await extract_triples_or_none(
        client,
        endpoint,
        model,
        drawer_text,
        timeout=timeout,
        use_response_format=use_response_format,
    )
    return triples or []
