"""One ``urlopen`` for every request that carries a credential.

``urllib.request.urlopen`` follows redirects, and its redirect handler copies
every header but the content ones onto the new request: ``Authorization``
and API-key headers included, whatever host the ``Location`` names. A sync
peer, an LLM or embedding endpoint, a Qdrant server or a hub that answered
``302 Location: http://elsewhere/`` would be handing the credential meant
for it to ``elsewhere``. Nothing MemPalace talks to legitimately redirects a
credentialed call, so this opener follows none: a 3xx is raised as the
``HTTPError`` it is, naming the target that was not followed.
"""

from __future__ import annotations

import socket
import threading
import urllib.request
from urllib.error import HTTPError


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Raise on every redirect instead of re-sending the request elsewhere."""

    def http_error_302(self, req, fp, code, msg, headers):
        location = headers.get("Location") or headers.get("URI") or ""
        raise HTTPError(
            req.full_url,
            code,
            f"{msg} (redirect to {location!r} not followed: the request carries credentials)",
            headers,
            fp,
        )

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


# Built on first use, not at import: an opener's HTTPSHandler creates the
# default SSL context and loads the CA store, about 22 ms measured on a lane
# host, and ``from mempalace import cli`` imports this module on every hook
# invocation (tests/benchmarks/test_performance_budgets.py).
_OPENER = None
_OPENER_LOCK = threading.Lock()


def _opener():
    global _OPENER
    if _OPENER is None:
        with _OPENER_LOCK:
            if _OPENER is None:
                _OPENER = urllib.request.build_opener(NoRedirectHandler)
    return _OPENER


def urlopen(url, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
    """``urllib.request.urlopen`` that never follows a redirect.

    Takes ``url``, ``data`` and ``timeout`` (not urllib's ``context``) and
    returns what urllib does; a 3xx reply raises ``HTTPError``.
    """
    return _opener().open(url, data, timeout)


# --- Fork: the one way to build an opener --------------------------------
#
# A redirect handler only helps if it is the one urllib consults: two
# redirect handlers in one opener share a priority, and whichever was added
# first answers the 3xx. So the package builds every opener here, with this
# module's handler and no other (xreview round 3 on techempower-org/mempalace
# PR 712); a test refuses build_opener and HTTPRedirectHandler anywhere else.


def build_opener(*handlers, proxies=None, context=None):
    """``urllib.request.build_opener`` with ``NoRedirectHandler`` installed.

    Callers pass settings, never handler objects: any handler, even one of an
    accepted type, can carry its own ``http_error_302`` and an earlier
    ``handler_order`` and answer a 3xx before ours (xreview rounds 5 and 8 on
    techempower-org/mempalace PR 712). So the handlers are built here, fresh:

    - ``proxies``: a mapping for a ``ProxyHandler`` (``{}`` means no proxy at
      all, as the daemon client needs); ``None`` keeps urllib's default.
    - ``context``: an ``ssl.SSLContext`` for an ``HTTPSHandler``; ``None``
      keeps urllib's default certificate checking.

    Any positional argument is a ``TypeError``.
    """
    if handlers:
        raise TypeError("_net.build_opener takes no handler objects; pass proxies= or context=")
    built = []
    if proxies is not None:
        built.append(urllib.request.ProxyHandler(dict(proxies)))
    if context is not None:
        built.append(urllib.request.HTTPSHandler(context=context))
    return urllib.request.build_opener(*built, NoRedirectHandler)
