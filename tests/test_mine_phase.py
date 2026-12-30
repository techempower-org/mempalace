"""A running mine reports its phase to the file its spawner names (#548)."""

import faulthandler
import json
import os
import signal
import stat
import sys

import pytest

from mempalace import mine_phase
from mempalace.convo_miner import mine_convos


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(mine_phase, "_state", {"phase": None, "since": 0.0, "written": 0.0})
    stack = {"file": None, "path": None}
    monkeypatch.setattr(mine_phase, "_stack", stack)
    yield
    if stack["file"]:
        faulthandler.unregister(signal.SIGUSR1)
        stack["file"].close()


def _read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def test_unset_env_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.delenv(mine_phase.ENV_VAR, raising=False)
    monkeypatch.chdir(tmp_path)
    mine_phase.report("open", files_total=3)
    assert list(tmp_path.iterdir()) == []


_can_dump = hasattr(signal, "SIGUSR1") and hasattr(faulthandler, "register")


@pytest.mark.parametrize(
    "armed",
    [pytest.param(True, marks=pytest.mark.skipif(not _can_dump, reason="no SIGUSR1")), False],
)
def test_report_writes_phase_counts_and_pid(tmp_path, monkeypatch, armed):
    if not armed:  # as on Windows: the record is the same, without a stack file
        monkeypatch.delattr(faulthandler, "register", raising=False)
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("file", file=2, files_total=5, chunks=40)
    rec = _read(target)
    assert rec["phase"] == "file"
    assert rec["pid"] == os.getpid()
    assert (rec["file"], rec["files_total"], rec["chunks"]) == (2, 5, 40)
    assert rec["since"] <= rec["updated"]
    assert ("stack_file" in rec, "stack_signal" in rec) == (armed, armed)
    names = ["phase.json", "phase.json.stack"] if armed else ["phase.json"]
    assert sorted(p.name for p in tmp_path.iterdir()) == names


def test_same_phase_is_throttled_and_a_new_phase_always_writes(tmp_path, monkeypatch):
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    clock = [1000.0]
    monkeypatch.setattr(mine_phase.time, "time", lambda: clock[0])

    mine_phase.report("normalize", file=1)
    clock[0] += 0.5
    mine_phase.report("normalize", file=2)
    assert _read(target)["file"] == 1  # inside the interval: skipped

    clock[0] += 0.1
    mine_phase.report("chunk", file=2)
    rec = _read(target)
    assert (rec["phase"], rec["since"]) == ("chunk", 1000.6)  # phase change: written

    clock[0] += 5.0
    mine_phase.report("chunk", file=3)
    rec = _read(target)
    assert rec["file"] == 3
    assert rec["since"] == 1000.6  # same phase keeps its start
    assert rec["updated"] == 1005.6


def test_unwritable_path_never_raises(tmp_path, monkeypatch):
    target = tmp_path / "missing-dir" / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("open")
    assert not target.exists()
    assert list(tmp_path.iterdir()) == []


def test_a_link_planted_at_the_tmp_name_is_not_written_through(tmp_path, monkeypatch):
    target = tmp_path / "phase.json"
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (tmp_path / f"phase.json.{os.getpid()}.tmp").symlink_to(victim)
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("open")
    assert victim.read_text() == "keep me"
    assert not target.is_symlink()
    assert _read(target)["phase"] == "open"


_needs_usr1 = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(signal, "SIGUSR1"), reason="no SIGUSR1"
)


@_needs_usr1
def test_sigusr1_dumps_every_thread_stack_to_the_named_file(tmp_path, monkeypatch):
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("file", file=1)
    rec = _read(target)
    assert rec["stack_file"] == f"{target}.stack"
    assert rec["stack_signal"] == "SIGUSR1"

    # What a spawner does to a mine that has sat in one phase too long.
    os.kill(os.getpid(), signal.SIGUSR1)
    mine_phase._stack["file"].flush()
    dump = (tmp_path / "phase.json.stack").read_text()
    assert "test_sigusr1_dumps_every_thread_stack_to_the_named_file" in dump

    # Armed once: later reports neither reopen nor truncate the file.
    mine_phase.report("validate")
    assert "test_sigusr1_dumps" in (tmp_path / "phase.json.stack").read_text()
    # ...and still name it by path, not by the fd faulthandler holds (Oracle on d4254543).
    later = _read(target)
    assert later["phase"] == "validate"
    assert (later["stack_file"], later["stack_signal"]) == (f"{target}.stack", "SIGUSR1")


@_needs_usr1
def test_the_dump_holds_a_thread_other_than_the_one_the_signal_lands_on(tmp_path, monkeypatch):
    """A mine's blocked read may sit on a worker thread: the dump covers every thread."""
    import threading

    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("file", file=1)
    # Armed, or the signal below kills the run.
    assert _read(target)["stack_file"] == f"{target}.stack"
    entered, release = threading.Event(), threading.Event()

    def _parked_worker_waiting_on_a_read():
        entered.set()
        release.wait(10)

    worker = threading.Thread(target=_parked_worker_waiting_on_a_read, daemon=True)
    worker.start()
    try:
        assert entered.wait(10)  # start() returns before the worker is in its target
        os.kill(os.getpid(), signal.SIGUSR1)
        mine_phase._stack["file"].flush()
        assert "_parked_worker_waiting_on_a_read" in (tmp_path / "phase.json.stack").read_text()
    finally:
        release.set()
        worker.join(10)


@_needs_usr1
@pytest.mark.parametrize("make", ["plain", "open_to_all", "second_name", "alias", "pipe"])
def test_an_existing_entry_at_the_stack_name_gives_way_to_a_fresh_file(tmp_path, monkeypatch, make):
    target = tmp_path / "phase.json"
    stack = tmp_path / "phase.json.stack"
    other = tmp_path / "other.txt"
    other.write_text("keep me")
    held = None
    if make in ("plain", "open_to_all"):
        stack.write_text("an earlier dump")
        stack.chmod(0o666 if make == "open_to_all" else 0o600)
        held = open(stack, encoding="utf-8")
    elif make == "pipe":
        os.mkfifo(stack)  # nobody reads it: opening it to write would wait for ever
    elif make == "second_name":
        os.link(other, stack)
    else:
        stack.symlink_to(other)
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("open")

    assert _read(target)["stack_file"] == str(stack)  # armed, or the signal below ends the run
    os.kill(os.getpid(), signal.SIGUSR1)
    assert other.read_text() == "keep me"
    if held is not None:
        with held:
            assert held.read() == "an earlier dump"  # the earlier file itself was not rewritten
    assert stat.S_ISREG(stack.lstat().st_mode)
    assert stack.stat().st_nlink == 1
    assert stat.S_IMODE(stack.stat().st_mode) == 0o600
    assert "test_an_existing_entry_at_the_stack_name" in stack.read_text()


@_needs_usr1
@pytest.mark.parametrize("kind", ["group_writable", "other_writable", "alias", "other_owner"])
def test_a_directory_the_miner_does_not_own_alone_is_not_armed(tmp_path, monkeypatch, caplog, kind):
    folder = tmp_path / "phases"
    folder.mkdir(mode=0o700)
    if kind == "group_writable":
        folder.chmod(0o770)
    elif kind == "other_writable":
        folder.chmod(0o707)
    elif kind == "alias":
        (tmp_path / "alias").symlink_to(folder)
        folder = tmp_path / "alias"
    else:
        uid = os.geteuid()
        monkeypatch.setattr(mine_phase.os, "geteuid", lambda: uid + 1)
    earlier = folder / "phase.json.stack"
    earlier.write_text("an earlier dump")
    target = folder / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    with caplog.at_level("WARNING"):
        mine_phase.report("open")
        mine_phase.report("chunk")

    rec = _read(target)
    assert rec["phase"] == "chunk"  # the phase report still lands
    assert "stack_file" not in rec and "stack_signal" not in rec
    assert mine_phase._stack["file"] is False
    assert earlier.read_text() == "an earlier dump"
    warned = [r.getMessage() for r in caplog.records if r.name == mine_phase.__name__]
    assert len(warned) == 1 and "open" in warned[0]  # once, naming the phase and no path
    assert str(tmp_path) not in warned[0]


@_needs_usr1
def test_a_bare_phase_file_name_is_armed_in_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(mine_phase.ENV_VAR, "phase.json")
    mine_phase.report("open")
    stack = os.path.join(os.getcwd(), "phase.json.stack")
    assert _read(tmp_path / "phase.json")["stack_file"] == stack
    assert os.path.exists(stack)
    # A later record, written from another directory, still names the file that exists.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    mine_phase.report("chunk")
    assert _read(elsewhere / "phase.json")["stack_file"] == stack


@pytest.mark.parametrize("armed", [pytest.param(True, marks=_needs_usr1), False])
def test_a_count_never_replaces_a_field_the_spawner_acts_on(tmp_path, monkeypatch, armed):
    if not armed:
        monkeypatch.delattr(faulthandler, "register", raising=False)
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))
    mine_phase.report("open", stack_file="x", stack_signal="y", pid=1, since=0, updated=0, file=3)
    rec = _read(target)
    assert rec["file"] == 3
    assert rec["pid"] == os.getpid() and 0 < rec["since"] <= rec["updated"]
    if armed:
        assert (rec["stack_file"], rec["stack_signal"]) == (f"{target}.stack", "SIGUSR1")
    else:
        assert "stack_file" not in rec and "stack_signal" not in rec


def test_convo_mine_walks_its_phases_in_order(tmp_path, monkeypatch, capsys):
    convos = tmp_path / "convos"
    convos.mkdir()
    (convos / "chat.txt").write_text(
        "> What is memory?\nMemory is persistence.\n\n"
        "> Why does it matter?\nIt enables continuity.\n\n"
        "> How do we build it?\nWith structured storage.\n"
    )
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))

    seen = []
    real = mine_phase.report

    def spy(phase, **counts):
        seen.append(phase)
        real(phase, **counts)

    monkeypatch.setattr("mempalace.convo_miner.report_phase", spy)
    mine_convos(str(convos), str(tmp_path / "palace"), wing="test_phase")
    capsys.readouterr()

    assert seen == [
        "open",
        "prefetch",
        "normalize",
        "chunk",
        "file",
        "lock",
        "reconcile",
        "write",
        "hallways",
        "validate",
        "done",
    ]
    rec = _read(target)
    assert rec["phase"] == "done"
    assert rec["drawers_filed"] >= 2


def _write_convo(convos, exchanges):
    (convos / "chat.txt").write_text(
        "".join(f"> Question {i}?\nAnswer number {i} is persistence.\n\n" for i in exchanges)
    )


def test_a_lock_wait_reads_as_lock_with_the_file_counts(tmp_path, monkeypatch, capsys):
    """The phase is written BEFORE the blocking per-file flock (#548)."""
    import contextlib

    import mempalace.convo_miner as convo_miner

    convos = tmp_path / "convos"
    convos.mkdir()
    _write_convo(convos, range(3))
    target = tmp_path / "phase.json"
    monkeypatch.setenv(mine_phase.ENV_VAR, str(target))

    at_lock = []
    real_lock = convo_miner.mine_lock

    @contextlib.contextmanager
    def watching_lock(source_file):
        at_lock.append(_read(target))
        with real_lock(source_file):
            yield

    monkeypatch.setattr(convo_miner, "mine_lock", watching_lock)
    mine_convos(str(convos), str(tmp_path / "palace"), wing="test_phase")
    capsys.readouterr()

    assert len(at_lock) == 1
    rec = at_lock[0]
    assert rec["phase"] == "lock"
    assert (rec["file"], rec["files_total"]) == (1, 1)
    assert rec["chunks"] >= 2


def test_a_re_mine_of_a_shrunk_file_reports_its_purge(tmp_path, monkeypatch, capsys):
    convos = tmp_path / "convos"
    convos.mkdir()
    palace = str(tmp_path / "palace")
    _write_convo(convos, range(4))
    mine_convos(str(convos), palace, wing="test_phase")

    # Shrink the file and move its mtime, so the second pass re-mines it
    # with fewer chunks and leaves orphans to delete.
    _write_convo(convos, range(2))
    st = os.stat(convos / "chat.txt")
    os.utime(convos / "chat.txt", (st.st_atime, st.st_mtime + 10))

    seen = []
    real = mine_phase.report

    def spy(phase, **counts):
        seen.append((phase, counts))
        real(phase, **counts)

    monkeypatch.setattr("mempalace.convo_miner.report_phase", spy)
    monkeypatch.setenv(mine_phase.ENV_VAR, str(tmp_path / "phase.json"))
    mine_convos(str(convos), palace, wing="test_phase")
    capsys.readouterr()

    phases = [p for p, _ in seen]
    assert "refresh" in phases
    assert phases.index("lock") < phases.index("reconcile") < phases.index("refresh")
    assert phases.index("refresh") < phases.index("purge") < phases.index("hallways")
    purge = dict(seen)["purge"]
    assert purge["orphans"] >= 1
    assert purge["file"] == 1
