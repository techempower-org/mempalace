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


_OPENER = urllib.request.build_opener(NoRedirectHandler)


def urlopen(url, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT):
    """``urllib.request.urlopen`` that never follows a redirect.

    Same arguments and return value; a 3xx reply raises ``HTTPError``.
    """
    return _OPENER.open(url, data, timeout)


# --- Fork: the one way to build an opener --------------------------------
#
# A redirect handler only helps if it is the one urllib consults: two
# redirect handlers in one opener share a priority, and whichever was added
# first answers the 3xx. So the package builds every opener here, with this
# module's handler and no other (xreview round 3 on techempower-org/mempalace
# PR 712); a test refuses build_opener and HTTPRedirectHandler anywhere else.


# The only handlers a caller may add: they choose a proxy or a TLS context
# and touch no response. Any other handler could answer a 3xx before ours,
# whatever class it derives from (xreview round 5 on PR 712: a plain
# BaseHandler with http_error_302 and a lower handler_order), so an exact
# type from this list is required.
_ALLOWED_HANDLERS = (urllib.request.ProxyHandler, urllib.request.HTTPSHandler)


def build_opener(*handlers):
    """``urllib.request.build_opener`` with ``NoRedirectHandler`` installed.

    Extra handlers may only be ``ProxyHandler`` or ``HTTPSHandler`` instances
    (exact types); anything else is a ``TypeError``.
    """
    for handler in handlers:
        if isinstance(handler, type) or type(handler) not in _ALLOWED_HANDLERS:
            name = handler.__name__ if isinstance(handler, type) else type(handler).__name__
            raise TypeError(
                f"{name}: _net.build_opener takes only ProxyHandler or HTTPSHandler instances"
            )
    return urllib.request.build_opener(*handlers, NoRedirectHandler)
