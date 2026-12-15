# `mempalace._net`

Source: [`mempalace/_net.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/_net.py)

One ``urlopen`` for every request that carries a credential.

``urllib.request.urlopen`` follows redirects, and its redirect handler copies
every header but the content ones onto the new request: ``Authorization``
and API-key headers included, whatever host the ``Location`` names. A sync
peer, an LLM or embedding endpoint, a Qdrant server or a hub that answered
``302 Location: http://elsewhere/`` would be handing the credential meant
for it to ``elsewhere``. Nothing MemPalace talks to legitimately redirects a
credentialed call, so this opener follows none: a 3xx is raised as the
``HTTPError`` it is, naming the target that was not followed.

## Classes

### `class NoRedirectHandler(urllib.request.HTTPRedirectHandler)`

Raise on every redirect instead of re-sending the request elsewhere.

#### `http_error_302`

```python
def http_error_302(self, req, fp, code, msg, headers)
```

## Functions

### `urlopen`

```python
def urlopen(url, data = None, timeout = socket._GLOBAL_DEFAULT_TIMEOUT)
```

``urllib.request.urlopen`` that never follows a redirect.

Takes ``url``, ``data`` and ``timeout`` (not urllib's ``context``) and
returns what urllib does; a 3xx reply raises ``HTTPError``.

### `build_opener`

```python
def build_opener(*handlers, proxies = None, context = None)
```

``urllib.request.build_opener`` with ``NoRedirectHandler`` installed.

Callers pass settings, never handler objects: any handler, even one of an
accepted type, can carry its own ``http_error_302`` and an earlier
``handler_order`` and answer a 3xx before ours (xreview rounds 5 and 8 on
techempower-org/mempalace PR 712). So the handlers are built here, fresh:

- ``proxies``: a mapping for a ``ProxyHandler`` (``&#123;}`` means no proxy at
  all, as the daemon client needs); ``None`` keeps urllib's default.
- ``context``: an ``ssl.SSLContext`` for an ``HTTPSHandler``; ``None``
  keeps urllib's default certificate checking.

Any positional argument is a ``TypeError``.
