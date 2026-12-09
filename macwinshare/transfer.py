"""Packing and unpacking file payloads.

Files travel as a single in-memory zip so that a folder copy, a multi-file
selection and a single file all use one code path. Extraction is deliberately
paranoid about member names: a zip is attacker-controlled data even when it
arrives over an authenticated channel.
"""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path

from .util import human_bytes, logger, safe_filename, unique_path

DEFAULT_MAX_DECOMPRESSED_MB = 512
DEFAULT_MAX_MEMBERS = 1000


class TransferTooLarge(ValueError):
    pass


def _iter_files(paths: list[Path]) -> list[tuple[Path, str]]:
    """Expand the selection into (absolute path, archive name) pairs."""
    out: list[tuple[Path, str]] = []
    for path in paths:
        if path.is_dir():
            root = path.parent
            for dirpath, _dirnames, filenames in os.walk(path):
                for name in filenames:
                    full = Path(dirpath) / name
                    if full.is_symlink() or not full.is_file():
                        continue
                    out.append((full, str(full.relative_to(root)).replace(os.sep, "/")))
        elif path.is_file():
            out.append((path, path.name))
    return out


def measure(paths: list[Path]) -> int:
    total = 0
    for full, _ in _iter_files(paths):
        try:
            total += full.stat().st_size
        except OSError:
            pass
    return total


def pack(paths: list[Path], max_bytes: int) -> tuple[bytes, list[dict]]:
    """Zip the selection. Returns (archive bytes, manifest entries)."""
    entries = _iter_files(paths)
    if not entries:
        raise ValueError("nothing to send")

    raw_total = measure(paths)
    if raw_total > max_bytes:
        raise TransferTooLarge(
            f"{human_bytes(raw_total)} exceeds the {human_bytes(max_bytes)} limit"
        )

    manifest: list[dict] = []
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for full, arcname in entries:
            try:
                zf.write(full, arcname)
                manifest.append({"name": arcname, "size": full.stat().st_size})
            except OSError as exc:
                logger().warning("skipping %s: %s", full, exc)

    if not manifest:
        raise ValueError("every file in the selection was unreadable")
    return buf.getvalue(), manifest


def pack_to_path(
    paths: list[Path], max_bytes: int, dest_path: Path
) -> tuple[str, list[dict]]:
    """Stream-zip the selection directly to `dest_path`.

    Returns `(sha256_hex, manifest)` using deterministic ZIP timestamps so
    identical inputs produce identical hashes.
    """
    entries = _iter_files(paths)
    if not entries:
        raise ValueError("nothing to send")

    raw_total = measure(paths)
    if raw_total > max_bytes:
        raise TransferTooLarge(
            f"{human_bytes(raw_total)} exceeds the {human_bytes(max_bytes)} limit"
        )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as zf:
        for full, arcname in sorted(entries, key=lambda pair: pair[1]):
            try:
                size = full.stat().st_size
                zi = zipfile.ZipInfo(filename=arcname, date_time=(1980, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                with full.open("rb") as src, zf.open(zi, "w") as dst:
                    while chunk := src.read(1 << 20):
                        dst.write(chunk)
                manifest.append({"name": arcname, "size": size})
            except OSError as exc:
                logger().warning("skipping %s: %s", full, exc)

    if not manifest:
        try:
            dest_path.unlink()
        except OSError:
            pass
        raise ValueError("every file in the selection was unreadable")

    digest = hashlib.sha256()
    with dest_path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest(), manifest


def _safe_member(name: str) -> Path | None:
    """Turn an archive member name into a safe relative path, or None to skip."""
    name = name.replace("\\", "/")
    if name.startswith("/") or name.endswith("/"):
        return None  # absolute POSIX path or directory entry
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    if not parts:
        return None
    # Drive letters are neutralized by safe_filename (e.g. "C:" -> "C_"), keeping
    # extracted files strictly inside dest_root.
    return Path(*[safe_filename(p) for p in parts])


def unpack(
    archive: bytes,
    dest_root: Path,
    max_decompressed_mb: int = DEFAULT_MAX_DECOMPRESSED_MB,
    max_members: int = DEFAULT_MAX_MEMBERS,
) -> list[Path]:
    """Extract into a fresh subdirectory of dest_root. Returns top-level paths."""
    log = logger()
    written: list[Path] = []
    top_level: list[Path] = []
    max_bytes = max(1, int(max_decompressed_mb)) * 1024 * 1024

    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        raw_infos = zf.infolist()
        if len(raw_infos) > max_members:
            raise TransferTooLarge(
                f"archive has {len(raw_infos)} entries (limit {max_members})"
            )
        members = [(info, _safe_member(info.filename)) for info in raw_infos]
        members = [(info, rel) for info, rel in members if rel is not None]
        if not members:
            if raw_infos:
                return []
            raise ValueError("archive contained no usable files")

        declared_total = sum(max(0, info.file_size) for info, _ in members)
        if declared_total > max_bytes:
            raise TransferTooLarge(
                f"archive expands to {human_bytes(declared_total)} "
                f"(limit {human_bytes(max_bytes)})"
            )

        # A single file lands directly in Received; anything else gets a folder so
        # a big multi-file paste does not scatter across the directory.
        single = len(members) == 1 and len(members[0][1].parts) == 1
        if single:
            base = dest_root
        else:
            roots = sorted({rel.parts[0] for _, rel in members})
            shared_root = len(roots) == 1
            folder = roots[0] if shared_root else "Clipboard files"
            base = unique_path(dest_root, safe_filename(folder))
            base.mkdir(parents=True, exist_ok=True)
            if shared_root:
                # The folder we just made is named after that root; drop it from
                # member paths so we do not end up with Received/Photos/Photos/...
                members = [
                    (info, Path(*rel.parts[1:]) if len(rel.parts) > 1 else rel)
                    for info, rel in members
                ]
            top_level.append(base)

        total_written = 0
        for info, rel in members:
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if single:
                target = unique_path(base, target.name)
            try:
                with zf.open(info) as src, target.open("wb") as dst:
                    while chunk := src.read(1 << 20):
                        total_written += len(chunk)
                        if total_written > max_bytes:
                            raise TransferTooLarge(
                                f"archive exceeded {human_bytes(max_bytes)} during extraction"
                            )
                        dst.write(chunk)
            except TransferTooLarge:
                try:
                    target.unlink()
                except OSError:
                    pass
                raise
            except (OSError, zipfile.BadZipFile) as exc:
                log.warning("could not write %s: %s", target, exc)
                continue
            written.append(target)
            if single:
                top_level.append(target)

    if not written:
        raise ValueError("no files could be written")
    return top_level or written
