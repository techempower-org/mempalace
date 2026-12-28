"""What the add_drawer stale-tail tests share: mcp/test_add_drawer_stale_tail.py (Chroma) and
test_backends_postgres.py."""

WORDS = " ".join(f"word{i}" for i in range(700))  # 5489 characters: 7 rows at 800, 4 at 1600


class Palace:
    def __init__(self, monkeypatch, config, col):
        self.monkeypatch, self.config, self.col = monkeypatch, config, col

    def add(self, text=WORDS, size=None):
        from mempalace.mcp_server import tool_add_drawer

        if size is not None:
            self.monkeypatch.setattr(type(self.config), "chunk_size", property(lambda _s: size))
        return tool_add_drawer(wing="w", room="r", content=text)

    def rows(self, drawer_id):
        """{id suffix: split_total} of every physical row of the drawer."""
        got = self.col.get(include=["metadatas"])
        return {
            i[len(drawer_id) :]: (m or {}).get("split_total")
            for i, m in zip(got["ids"], got["metadatas"])
            if i.startswith(drawer_id)
        }

    @staticmethod
    def text(drawer_id):
        from mempalace.mcp_server import tool_get_drawer

        return tool_get_drawer(drawer_id)["content"]

    def update(self, drawer_id, stamped=True, **fields):
        """update_drawer; ``stamped=False`` leaves the rows as a writer that sets no last_modified would."""
        from mempalace.mcp_server import tool_update_drawer

        assert tool_update_drawer(drawer_id, **fields)["success"] is True
        if not stamped:
            got = self.col.get(include=["metadatas"])
            rows = [(i, m) for i, m in zip(got["ids"], got["metadatas"]) if i.startswith(drawer_id)]
            self.col.update(
                ids=[i for i, _m in rows],
                metadatas=[{"last_modified": m["filed_at"]} for _i, m in rows],
            )

    def unfinished(self, text=WORDS):
        """A drawer split at 800, then added whole while the delete fails: its one row and 7 old chunks."""

        def refuses(_real, **_kw):
            raise RuntimeError("delete refused")

        did = self.add(text, size=800)["drawer_id"]
        restore = self.wrap(delete=refuses)
        assert self.add(text, size=10_000)["success"] is False
        restore()
        assert set(self.rows(did)) == {"", *chunks(7)}
        return did

    def rewrite(self, drawer_id, size):
        """Store WORDS' ``size`` layout as a second writer's add would, whatever is there now."""
        from mempalace.mcp_server import _build_chunk_rows

        got = self.col.get(ids=[f"{drawer_id}_chunk_000000"], include=["metadatas"])
        now = "2030-01-01T00:00:00"
        meta = {**got["metadatas"][0], "filed_at": now, "last_modified": now}
        ids, docs, metas = _build_chunk_rows(drawer_id, WORDS, meta, size)
        self.col.upsert(ids=ids, documents=docs, metadatas=metas)

    def just_before_the_delete(self, act):
        """Run ``act`` once, when the add has read its rows back and is about to delete the old ones."""
        ran = []

        def delete(real, **kw):
            if not ran:
                ran.append(kw)
                restore()
                act()
            return real(**kw)

        restore = self.wrap(delete=delete)
        return ran

    def wrap(self, **methods):
        """Replace methods of the collection the tool sees; each gets the real method first."""
        from mempalace import mcp_server

        real = mcp_server._get_collection

        class Wrapped:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                inner = getattr(self._inner, name)
                if name not in methods:
                    return inner
                return lambda *a, **kw: methods[name](inner, *a, **kw)

        self.monkeypatch.setattr(
            mcp_server, "_get_collection", lambda *a, **kw: Wrapped(real(*a, **kw))
        )
        return lambda: self.monkeypatch.setattr(mcp_server, "_get_collection", real)


def chunks(n):
    return {f"_chunk_{i:06d}": n for i in range(n)}


def words(*span):
    return " ".join(f"word{i}" for i in range(*span))


# A made-up token: any redaction takes it, and it holds no blank.
TOKEN = "gh" + "p_" + "Fake0Token1" * 3 + "abc"


def with_token(*span):
    """word0..word699 with TOKEN after word50, less the words in ``span``."""
    cut = range(*span) if span else ()
    return " ".join(
        f"word{i} {TOKEN}" if i == 50 else f"word{i}" for i in range(700) if i not in cut
    )
