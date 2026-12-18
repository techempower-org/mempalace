"""Session transcripts compressed with zstd: ``<session>.jsonl.zst``.

A transcript retention job may compress a session file with the ``zstd`` tool
and delete the original. The ``.zst`` stands for its ``.jsonl``:
:func:`logical_source` is the name it stands for, :func:`physical_source` the
file that holds a transcript's bytes now (the ``.jsonl`` while it is there,
else its ``.zst``), and the readers here give back the original bytes.

A ``.zst`` that cannot be read in full raises :class:`CompressedSourceError`:
a truncated or corrupt stream, trailing bytes that are not a frame, output
past the size bound, or no ``zstandard`` package (an optional extra:
``pip install 'mempalace[zstd]'``). The python ``zstandard`` stream readers
return a truncated frame's bytes without an error, so this reader checks that
every frame ended.
"""

from __future__ import annotations

import io
import os
from typing import BinaryIO

ZST_SUFFIX = ".zst"
# Only a session transcript is read compressed; other sources are unchanged.
COMPRESSED_SUFFIXES = (".jsonl.zst",)
# Compressed bytes handed to the decompressor at once. zstd can expand a few
# KB into tens of MB (a run of one byte), so a small step bounds the memory
# one step takes; the size bound is checked after every step.
_STEP = 2048


class CompressedSourceError(Exception):
    """A compressed transcript that could not be read in full.

    Deliberately neither an ``OSError`` nor a ``ValueError``: the convo miner
    records a file whose read fails with those as filed (a zero-chunk
    sentinel), and a ``.zst`` that failed to read must stay eligible for a
    later mine instead.
    """


def is_compressed(path) -> bool:
    """Whether ``path`` names a compressed session transcript: exactly ``.jsonl.zst``, as the ``zstd`` tool writes it.

    Case-sensitive, so that every name this accepts is one :func:`physical_source` finds again.
    """
    return str(path).endswith(COMPRESSED_SUFFIXES)


def logical_source(path) -> str:
    """The identity a transcript is recorded under: ``x.jsonl`` for ``x.jsonl.zst``, else ``path``."""
    text = str(path)
    return text[: -len(ZST_SUFFIX)] if is_compressed(text) else text


def physical_source(source_file) -> str:
    """The file that holds ``source_file``'s bytes now: the file itself, or else its ``.zst``."""
    text = str(source_file)
    if text.lower().endswith(".jsonl") and not os.path.lexists(text):
        compressed = text + ZST_SUFFIX
        if os.path.lexists(compressed):
            return compressed
    return text


def source_mtime(source_file) -> float:
    """The mtime of the file that holds ``source_file`` now (see :func:`physical_source`)."""
    return os.path.getmtime(physical_source(source_file))


class _ZstdReader(io.RawIOBase):
    """The decompressed bytes of an open ``.zst`` file, frame after frame, checked to the end."""

    def __init__(self, fh: BinaryIO, name: str, max_bytes: int):
        super().__init__()
        try:
            import zstandard
        except ImportError as exc:
            raise CompressedSourceError(
                f"{name}: reading .zst transcripts needs the zstandard package "
                "(pip install 'mempalace[zstd]')"
            ) from exc
        self._zstd = zstandard
        self._fh = fh
        self._name = name
        self._max = max_bytes
        self._dctx = zstandard.ZstdDecompressor()
        self._dobj = self._dctx.decompressobj()
        self._fed = False  # the current frame has been given bytes
        self._pending = b""  # decompressed bytes not handed out yet, from self._at on
        self._at = 0
        self._out = 0
        self._ended = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        while self._at == len(self._pending) and not self._ended:
            self._step()
        n = min(len(buffer), len(self._pending) - self._at)
        buffer[:n] = self._pending[self._at : self._at + n]
        self._at += n
        return n

    def _step(self) -> None:
        try:
            data = self._fh.read(_STEP)
        except OSError as exc:  # an OSError would be taken as "unreadable, record as filed"
            raise CompressedSourceError(f"{self._name}: read failed ({exc})") from exc
        if not data:
            if not (self._fed and self._dobj.eof):
                raise CompressedSourceError(
                    f"{self._name}: the zstd stream ends inside a frame (truncated or empty)"
                )
            self._ended = True
            return
        out = []
        while data:
            if self._dobj.eof:  # the previous frame ended: the rest is the next frame
                self._dobj = self._dctx.decompressobj()
                self._fed = False
            try:
                out.append(self._dobj.decompress(data))
            except self._zstd.ZstdError as exc:
                raise CompressedSourceError(
                    f"{self._name}: not a valid zstd stream ({exc})"
                ) from exc
            self._fed = True
            data = self._dobj.unused_data if self._dobj.eof else b""
        chunk = b"".join(out)
        self._out += len(chunk)
        if self._out > self._max:
            raise CompressedSourceError(
                f"{self._name}: more than {self._max} bytes when decompressed"
            )
        self._pending, self._at = chunk, 0

    def close(self) -> None:
        try:
            self._fh.close()
        finally:
            super().close()


def open_transcript_text(path, max_bytes: int, errors: str):
    """A transcript as UTF-8 text with ``errors``: the file itself, or a ``.jsonl.zst`` decompressed (bounded by ``max_bytes``).

    For readers that open a plain transcript with ``open(path, encoding="utf-8", errors=...)``; a ``.zst`` gives them
    the same text. Raises :class:`CompressedSourceError` for a ``.zst`` that cannot be read in full.
    """
    if not is_compressed(path):
        return open(path, encoding="utf-8", errors=errors)
    raw = open_decompressed(open(path, "rb"), str(path), max_bytes, binary=True)
    return io.TextIOWrapper(raw, encoding="utf-8", errors=errors)


def open_decompressed(fh: BinaryIO, name: str, max_bytes: int, binary: bool):
    """``fh`` (an open ``.zst`` file) as its decompressed bytes, or as UTF-8 text like a plain transcript.

    Takes ownership of ``fh``: closing the result closes it, and so does a failure here.
    """
    try:
        raw = _ZstdReader(fh, name, max_bytes)
    except BaseException:
        fh.close()
        raise
    buffered = io.BufferedReader(raw)
    if binary:
        return buffered
    return io.TextIOWrapper(buffered, encoding="utf-8-sig", errors="replace")
