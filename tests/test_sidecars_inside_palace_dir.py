"""tunnels.json and hallways.json live inside the palace dir (mempalace#488).

They used to resolve beside it (``dirname(palace_path)``), so two palaces that are siblings (``~/palaces/a`` and
``~/palaces/b``, or every pytest ``tmp_path`` of one run) read and wrote one file, and one palace's tunnels showed
up in the other. A file still at the old place is never merged or moved: it is named in a warning, once a process.
"""

from __future__ import annotations

import json
import logging
import os

from mempalace import hallways as hallways_mod
from mempalace import palace_graph
from mempalace.config import MempalaceConfig

_TUNNEL = {
    "id": "t1",
    "source": {"wing": "a", "room": "r"},
    "target": {"wing": "b", "room": "r"},
    "label": "",
}


def _cfg(tmp_path, palace: str) -> MempalaceConfig:
    cfg = MempalaceConfig(config_dir=tmp_path / "config")
    cfg._file_config["palace_path"] = str(tmp_path / palace)
    return cfg


def test_the_files_resolve_inside_the_palace_dir(tmp_path):
    cfg = _cfg(tmp_path, "palace")
    assert cfg.tunnel_file == str(tmp_path / "palace" / "tunnels.json")
    assert cfg.hallway_file == str(tmp_path / "palace" / "hallways.json")
    assert palace_graph._get_tunnel_file(cfg) == cfg.tunnel_file
    assert hallways_mod._get_hallway_file(cfg) == cfg.hallway_file


def test_sibling_palaces_do_not_share_tunnels(tmp_path):
    a, b = _cfg(tmp_path, "a"), _cfg(tmp_path, "b")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    palace_graph._save_tunnels([_TUNNEL], a)
    assert palace_graph._load_tunnels(a) == [_TUNNEL]
    assert palace_graph._load_tunnels(b) == []


def test_sibling_palaces_do_not_share_hallways(tmp_path):
    a, b = _cfg(tmp_path, "a"), _cfg(tmp_path, "b")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    record = {"id": "h1", "wing": "w", "entity_a": "x", "entity_b": "y", "co_occurrence_count": 2}
    hallways_mod._save_hallways([record], a)
    assert [h["id"] for h in hallways_mod._load_hallways(a)] == ["h1"]
    assert hallways_mod._load_hallways(b) == []


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_a_tunnels_file_left_beside_the_palace_is_named_not_read(tmp_path, caplog):
    cfg = _cfg(tmp_path, "palace")
    (tmp_path / "palace").mkdir()
    outside = tmp_path / "tunnels.json"
    outside.write_text(json.dumps([_TUNNEL]), encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        assert palace_graph._load_tunnels(cfg) == [], "never merged"
        palace_graph._load_tunnels(cfg)
    said = [m for m in _warnings(caplog) if str(outside) in m]
    assert len(said) == 1, "named once a process, not on every read"
    assert cfg.tunnel_file in said[0]
    assert json.loads(outside.read_text(encoding="utf-8")) == [_TUNNEL], "left where it was"
    assert not os.path.exists(cfg.tunnel_file), "nothing moved"


def test_when_both_hold_a_tunnels_file_the_palace_dir_wins_and_the_other_is_named(tmp_path, caplog):
    cfg = _cfg(tmp_path, "palace")
    (tmp_path / "palace").mkdir()
    outside = tmp_path / "tunnels.json"
    outside.write_text(json.dumps([dict(_TUNNEL, id="other")]), encoding="utf-8")
    palace_graph._save_tunnels([_TUNNEL], cfg)

    with caplog.at_level(logging.WARNING):
        assert palace_graph._load_tunnels(cfg) == [_TUNNEL]
    said = [m for m in _warnings(caplog) if str(outside) in m]
    assert len(said) == 1 and cfg.tunnel_file in said[0]
    assert json.loads(outside.read_text(encoding="utf-8"))[0]["id"] == "other", "left where it was"


def test_a_hallways_file_left_beside_the_palace_is_named_not_read(tmp_path, caplog):
    cfg = _cfg(tmp_path, "palace")
    (tmp_path / "palace").mkdir()
    outside = tmp_path / "hallways.json"
    outside.write_text(json.dumps([{"id": "old", "wing": "w"}]), encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        assert hallways_mod._load_hallways(cfg) == []
        assert list(hallways_mod._iter_hallways(cfg)) == []
    said = [m for m in _warnings(caplog) if str(outside) in m]
    assert len(said) == 1 and cfg.hallway_file in said[0]


def test_when_both_hold_a_hallways_file_the_streaming_read_names_the_other(tmp_path, caplog):
    cfg = _cfg(tmp_path, "palace")
    (tmp_path / "palace").mkdir()
    outside = tmp_path / "hallways.json"
    outside.write_text(json.dumps([{"id": "old", "wing": "w"}]), encoding="utf-8")
    record = {"id": "h1", "wing": "w", "entity_a": "x", "entity_b": "y", "co_occurrence_count": 2}
    hallways_mod._save_hallways([record], cfg)

    with caplog.at_level(logging.WARNING):
        assert [h["id"] for h in hallways_mod._iter_hallways(cfg)] == ["h1"]
    said = [m for m in _warnings(caplog) if str(outside) in m]
    assert len(said) == 1 and cfg.hallway_file in said[0]
