"""``mine --workers N`` stamps a file with the mtime of its own read, as the serial mine does (row 500f0d7a).

The prepare half read the file by its path and took its mtime after chunking: text appended in between was stored
under the newer mtime without being read, so the next mine took the file as unchanged and never filed it.
"""

import os

import chromadb
import pytest

from mempalace import miner

HEAD = "".join(f"head line {i} about the build\n" for i in range(40))
TAIL = "the appended tail names the zebra crossing\n"


def _documents(palace):
    col = chromadb.PersistentClient(path=str(palace)).get_collection("mempalace_drawers")
    got = col.get(include=["documents", "metadatas"])
    return "\n".join(got["documents"]), {m["source_mtime"] for m in got["metadatas"]}


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    source = root / "notes.md"
    source.write_text(HEAD)
    os.utime(source, (1_700_000_000, 1_700_000_000))
    return root, source, tmp_path / "palace"


@pytest.mark.parametrize("workers", [1, 2])
def test_an_append_between_the_read_and_the_stamp_is_mined_next_run(project, monkeypatch, workers):
    root, source, palace = project
    real_chunk_text = miner.chunk_text

    def append_then_chunk(content, source_file, **kwargs):
        with open(source, "a") as fh:
            fh.write(TAIL)
        os.utime(source, (1_700_000_999, 1_700_000_999))
        return real_chunk_text(content, source_file, **kwargs)

    with monkeypatch.context() as during:
        during.setattr(miner, "chunk_text", append_then_chunk)
        miner.mine(str(root), str(palace), workers=workers)
    text, mtimes = _documents(palace)
    assert "head line 0" in text and TAIL.strip() not in text  # the append came after the read
    assert mtimes == {1_700_000_000}

    miner.mine(str(root), str(palace), workers=workers)
    text, mtimes = _documents(palace)
    assert TAIL.strip() in text
    assert mtimes == {1_700_000_999}


@pytest.mark.parametrize("workers", [1, 2])
def test_a_file_that_became_a_link_out_of_the_project_is_not_read(
    project, tmp_path, monkeypatch, workers
):
    """The scan skips links; one put in a file's place after the scan is not followed either."""
    root, source, palace = project
    (root / "other.md").write_text(HEAD)
    outside = tmp_path / "outside.md"
    outside.write_text("the outside text names the zebra crossing\n" * 20)
    real_scan = miner.scan_project

    def scan_then_swap(*args, **kwargs):
        files = real_scan(*args, **kwargs)
        assert source.name in {f.name for f in files}
        source.unlink()
        source.symlink_to(outside)
        return files

    monkeypatch.setattr(miner, "scan_project", scan_then_swap)
    miner.mine(str(root), str(palace), workers=workers)
    text, _ = _documents(palace)
    assert "head line 0" in text  # the mine ran
    assert "outside text" not in text


@pytest.mark.skipif(not hasattr(os, "O_NOFOLLOW"), reason="no O_NOFOLLOW on this platform")
@pytest.mark.parametrize("workers", [1, 2])
def test_a_file_that_became_a_link_inside_the_project_is_not_read(project, monkeypatch, workers):
    """The link's target is in the project, so only O_NOFOLLOW stops it: the root check lets it through."""
    root, source, palace = project
    (root / "other.md").write_text(HEAD)
    skipped = root / "hidden.bin"
    skipped.write_text("the hidden text names the zebra crossing\n" * 20)
    real_scan = miner.scan_project

    def scan_then_swap(*args, **kwargs):
        files = real_scan(*args, **kwargs)
        names = {f.name for f in files}
        assert source.name in names and skipped.name not in names
        source.unlink()
        source.symlink_to(skipped)
        return files

    monkeypatch.setattr(miner, "scan_project", scan_then_swap)
    miner.mine(str(root), str(palace), workers=workers)
    text, _ = _documents(palace)
    assert "head line 0" in text  # the mine ran
    assert "hidden text" not in text


@pytest.mark.parametrize("workers", [1, 2])
def test_the_stamp_is_taken_before_the_read(project, monkeypatch, workers):
    """An append as soon as the read has returned: a stat after the read would stamp it as mined."""
    root, source, palace = project
    real_fdopen = os.fdopen
    appended = []

    def fdopen(fd, *args, **kwargs):
        fh = real_fdopen(fd, *args, **kwargs)
        if not appended and os.path.samestat(os.fstat(fd), os.stat(source)):
            real_read = fh.read

            def read_then_append(*a):
                content = real_read(*a)
                if not appended:
                    appended.append(True)
                    with open(source, "a") as out:
                        out.write(TAIL)
                    os.utime(source, (1_700_000_999, 1_700_000_999))
                return content

            fh.read = read_then_append
        return fh

    with monkeypatch.context() as during:
        during.setattr(os, "fdopen", fdopen)
        miner.mine(str(root), str(palace), workers=workers)
    assert appended
    text, mtimes = _documents(palace)
    assert "head line 0" in text and TAIL.strip() not in text  # the append came after the read
    assert mtimes == {1_700_000_000}

    miner.mine(str(root), str(palace), workers=workers)
    text, mtimes = _documents(palace)
    assert TAIL.strip() in text
    assert mtimes == {1_700_000_999}


@pytest.mark.parametrize("workers", [1, 2])
def test_a_file_whose_directory_became_a_link_out_of_the_project_is_not_read(
    project, tmp_path, monkeypatch, workers
):
    """The root check refuses a parent replaced after the scan."""
    root, source, palace = project
    sub = root / "sub"
    sub.mkdir()
    (sub / "deep.md").write_text(HEAD)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "deep.md").write_text("the outside text names the zebra crossing\n" * 20)
    real_scan = miner.scan_project

    def scan_then_swap(*args, **kwargs):
        files = real_scan(*args, **kwargs)
        assert "deep.md" in {f.name for f in files}
        sub.rename(tmp_path / "moved")
        sub.symlink_to(outside, target_is_directory=True)
        return files

    monkeypatch.setattr(miner, "scan_project", scan_then_swap)
    miner.mine(str(root), str(palace), workers=workers)
    text, _ = _documents(palace)
    assert "head line 0" in text  # the mine ran: notes.md is still in place
    assert "outside text" not in text
