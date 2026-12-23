"""Open a harness's transcript file, plain or compressed. What its rows and pages mean is the reader's.

Codex compresses a rollout left untouched for 7 days to `<name>.zst` in place, keeping its
mtime and declaring the plain size, and restores the plain file on resume (#203). Every
byte boundary, cursor and fingerprint names the plain bytes, whichever form is on disk.
"""
from __future__ import annotations

import io
from pathlib import Path


class ZstdMissing(OSError):
    """This device's environment cannot decompress a Codex rollout that is there (#203)."""


def _zstd():
    try:
        import zstandard
    except ImportError as exc:
        raise ZstdMissing("Codex compressed rollout (.jsonl.zst) needs the zstandard package; "
                          "reinstall _governance/_engine/requirements.txt into this vault's .venv") from exc
    return zstandard


def on_disk(path) -> Path | None:
    """The rollout at `path` in the form on disk now, the plain file while both exist."""
    p = Path(path)
    plain = p.with_suffix("") if p.suffix == ".zst" else p
    return next((f for f in (plain, plain.with_name(plain.name + ".zst")) if f.exists()), None)


def rollouts(folder: Path, pattern: str) -> list[Path]:
    """Files matching the `.jsonl` glob `pattern`, plain or compressed, one per rollout."""
    return list(folder.glob(pattern)) + [
        p for p in folder.glob(pattern + ".zst") if not p.with_suffix("").exists()]


class _ZstdStream(io.RawIOBase):
    """Translate zstd decompression errors into ValueError and always close the underlying file."""

    def __init__(self, raw, zstandard):
        self._raw = raw
        self._error = zstandard.ZstdError
        try:
            self._reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True, closefd=True)
        except self._error as exc:
            raw.close()
            raise ValueError(f"unreadable Codex compressed rollout: {exc}") from exc

    def readable(self) -> bool:
        return True

    def readinto(self, b):
        try:
            return self._reader.readinto(b)
        except self._error as exc:
            raise ValueError(f"unreadable Codex compressed rollout: {exc}") from exc

    def tell(self) -> int:
        try:
            return self._reader.tell()
        except self._error as exc:
            raise ValueError(f"unreadable Codex compressed rollout: {exc}") from exc

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        try:
            return self._reader.seek(offset, whence)
        except self._error as exc:
            raise ValueError(f"unreadable Codex compressed rollout: {exc}") from exc

    def close(self) -> None:
        if not self.closed:
            try:
                self._reader.close()
            finally:
                self._raw.close()
                super().close()


def open_native(path):
    """A native transcript's plain bytes as a binary stream."""
    p = on_disk(path) or Path(path)
    if p.suffix != ".zst":
        return p.open("rb")
    zstandard = _zstd()
    return io.BufferedReader(_ZstdStream(p.open("rb"), zstandard))


def stat(p: Path) -> dict:
    """Size in plain bytes and mtime: a compressed rollout keeps both, so it is no new turn."""
    if p.suffix != ".zst":
        found = p.stat()
        return {"size": found.st_size, "mtime_ns": found.st_mtime_ns}
    zstandard = _zstd()
    with p.open("rb") as f:
        try:
            size = zstandard.frame_content_size(f.read(18))
        except zstandard.ZstdError as exc:
            raise ValueError(f"unreadable Codex compressed rollout: {exc}") from exc
    if size < 0:  # Codex always declares it; count the bytes of a file that does not.
        with open_native(p) as stream:
            size = sum(map(len, iter(lambda: stream.read(1 << 20), b"")))
    return {"size": size, "mtime_ns": p.stat().st_mtime_ns}
