"""Build the vault hash list that ``mempalace.redact`` checks every write against (Flow 462f3772).

    python -m mempalace.vault_hashes build     # one ``bw --nointeraction list items``; prints counts only
    python -m mempalace.vault_hashes status    # the list's age and size; prints no hash

Every secret field of every vault item (a login's password and TOTP seed, every hidden custom field, a card's
number and code, an identity's SSN, passport and licence numbers) of 6+ characters, trimmed and as is, is written
as ``vault_hash(key, value)`` (HMAC-SHA256, 8 bytes) to ``<config dir>/vault-hashes`` (0600) under a v1 header.
The key, 32 random bytes, is made once in ``<config dir>/vault-hash.key`` (0600, created exclusively) and kept
across rebuilds. No value, no item name and no hash is ever printed, logged or written anywhere else; the CLI's
stdout is parsed in memory and dropped. The list is replaced atomically (a temp file in the same directory, then a
rename), so a reader sees the old list or the new one, never part of one. A vault that cannot answer leaves the old
list in place and exits 4.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from typing import Any, Iterable, List

from .redact import (
    VAULT_HASHES_HEADER,
    _HASH_MAX,
    _HASH_MIN,
    _hash_files,
    vault_hash,
)

_SECRET_FIELD_TYPES = {1}  # Bitwarden custom field type 1 = hidden


def secret_values(items: Iterable[Any]) -> List[str]:
    """Every secret string in a ``bw list items`` answer (parsed JSON), as is and trimmed, 6..512 characters."""
    out: List[str] = []

    def add(v: Any) -> None:
        if isinstance(v, str):
            for s in {v, v.strip()}:
                if _HASH_MIN <= len(s) <= _HASH_MAX:
                    out.append(s)

    for it in items:
        if not isinstance(it, dict):
            continue
        login = it.get("login") or {}
        if isinstance(login, dict):
            add(login.get("password"))
            add(login.get("totp"))
        for f in it.get("fields") or []:
            if isinstance(f, dict) and f.get("type") in _SECRET_FIELD_TYPES:
                add(f.get("value"))
        card = it.get("card") or {}
        if isinstance(card, dict):
            add(card.get("number"))
            add(card.get("code"))
        ident = it.get("identity") or {}
        if isinstance(ident, dict):
            for k in ("ssn", "passportNumber", "licenseNumber"):
                add(ident.get(k))
    return out


def _key(path: str) -> bytes:
    """The HMAC key: read it, or create it once (O_EXCL, 0600)."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        with open(path, "r", encoding="ascii") as f:
            text = f.read().strip()
        if len(text) != 64:
            raise SystemExit("vault_hashes: the key file is malformed; not touched (exit 4)")
        return bytes.fromhex(text)
    key = secrets.token_bytes(32)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(key.hex() + "\n")
    return key


def _vault_items() -> List[Any]:
    bw = shutil.which("bw") or os.path.expanduser("~/.local/bin/bw")
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    failed = None
    try:
        r = subprocess.run(
            [bw, "--nointeraction", "list", "items"], capture_output=True, timeout=120, env=env
        )
    except (OSError, subprocess.SubprocessError) as exc:
        failed = type(exc).__name__
    if failed is not None:  # raised outside the except: no chained exception holding CLI output
        raise SystemExit(f"vault_hashes: vault unreachable ({failed}); old list kept (exit 4)")
    if r.returncode != 0:
        raise SystemExit(f"vault_hashes: vault answered rc {r.returncode}; old list kept (exit 4)")
    try:
        items = json.loads(r.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        items = None
    if not isinstance(items, list) or not items:
        raise SystemExit("vault_hashes: vault answered no item list; old list kept (exit 4)")
    return items


def build() -> int:
    list_path, key_path = _hash_files()
    os.makedirs(os.path.dirname(list_path), mode=0o700, exist_ok=True)
    key = _key(key_path)
    items = _vault_items()
    hashes = sorted({vault_hash(key, v) for v in secret_values(items)})
    if not hashes:
        raise SystemExit("vault_hashes: no secret field found; old list kept (exit 4)")
    tmp = f"{list_path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(VAULT_HASHES_HEADER + "\n" + "\n".join(hashes) + "\n")
        os.replace(tmp, list_path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print(f"vault_hashes: {len(hashes)} hashes from {len(items)} items written (0600)")
    return 0


def status() -> int:
    list_path, _key_path = _hash_files()
    try:
        st = os.stat(list_path)
        with open(list_path, "r", encoding="ascii") as f:
            n = sum(1 for _ in f) - 1
    except OSError:
        print("vault_hashes: no list")
        return 1
    print(
        f"vault_hashes: {n} hashes, built {(time.time() - st.st_mtime) / 3600:.1f} h ago, mode {st.st_mode & 0o777:o}"
    )
    return 0


def main(argv: List[str]) -> int:
    if argv == ["build"]:
        return build()
    if argv == ["status"]:
        return status()
    print("usage: python -m mempalace.vault_hashes build|status", file=sys.stderr)
    return 22


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
