# `mempalace.compressed_source`

Source: [`mempalace/compressed_source.py`](https://github.com/techempower-org/mempalace/blob/main/mempalace/compressed_source.py)

Session transcripts compressed with zstd: ``&lt;session>.jsonl.zst``.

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

## Classes

### `class CompressedSourceError(Exception)`

A compressed transcript that could not be read in full.

Deliberately neither an ``OSError`` nor a ``ValueError``: the convo miner
records a file whose read fails with those as filed (a zero-chunk
sentinel), and a ``.zst`` that failed to read must stay eligible for a
later mine instead.

## Functions

### `is_compressed`

```python
def is_compressed(path) -> bool
```

Whether ``path`` names a compressed session transcript: exactly ``.jsonl.zst``, as the ``zstd`` tool writes it.

Case-sensitive, so that every name this accepts is one :func:`physical_source` finds again.

### `logical_source`

```python
def logical_source(path) -> str
```

The identity a transcript is recorded under: ``x.jsonl`` for ``x.jsonl.zst``, else ``path``.

### `physical_source`

```python
def physical_source(source_file) -> str
```

The file that holds ``source_file``'s bytes now: the file itself, or else its ``.zst``.

### `source_mtime`

```python
def source_mtime(source_file) -> float
```

The mtime of the file that holds ``source_file`` now (see :func:`physical_source`).

### `open_transcript_text`

```python
def open_transcript_text(path, max_bytes: int, errors: str)
```

A transcript as UTF-8 text with ``errors``: the file itself, or a ``.jsonl.zst`` decompressed (bounded by ``max_bytes``).

For readers that open a plain transcript with ``open(path, encoding="utf-8", errors=...)``; a ``.zst`` gives them
the same text. Raises :class:`CompressedSourceError` for a ``.zst`` that cannot be read in full.

### `open_decompressed`

```python
def open_decompressed(fh: BinaryIO, name: str, max_bytes: int, binary: bool)
```

``fh`` (an open ``.zst`` file) as its decompressed bytes, or as UTF-8 text like a plain transcript.

Takes ownership of ``fh``: closing the result closes it, and so does a failure here.
