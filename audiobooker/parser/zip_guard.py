"""
Fail-closed ZIP resource guard for EPUB/DOCX parsers (Session 5 hardening).

EPUB and DOCX are both ZIP containers. ``ebooklib`` / ``python-docx`` decompress
their entries eagerly, so a malicious "zip bomb" — a few kilobytes on disk that
expand to many gigabytes in memory — is a denial-of-service vector that the
200 MB on-disk file cap does NOT catch (the on-disk size is the COMPRESSED size).

This module inspects the ZIP central directory via the stdlib :mod:`zipfile`
BEFORE any entry is decompressed, and refuses an archive whose:

  * entry count is implausibly high (``max_entries``),
  * total uncompressed size exceeds a ceiling (``max_total_uncompressed``), or
  * per-entry compression ratio (uncompressed / compressed) is implausibly high
    (``max_ratio``) for an entry large enough to matter.

It is deliberately dependency-light (stdlib only) and runs before the heavy
``ebooklib`` / ``python-docx`` import, so the guard fires even in an environment
where those optional libraries are not installed.

``zipfile.ZipInfo`` reads ``file_size`` / ``compress_size`` from the central
directory — i.e. the archive's own declared sizes, without decompressing a
single byte. A crafted archive can lie about these, but a lie that UNDERSTATES
the size only makes the archive look more benign than it is; the realistic bomb
(a highly compressible payload declared honestly) is caught here, and a liar
that overstates its sizes is refused on the overstated numbers. Decompression
itself is still bounded by the downstream library and the OS.
"""

from __future__ import annotations

import logging
import zipfile
from pathlib import Path

logger = logging.getLogger("audiobooker.parser")

# Maximum number of entries in the archive's central directory. A real EPUB is
# a few dozen to a few hundred documents + images; a DOCX with many embedded
# images is still well under this. 100k is a generous ceiling that no honest
# book approaches but a "many tiny files" DoS archive blows straight past.
_MAX_ZIP_ENTRIES = 100_000

# Maximum total UNCOMPRESSED size across every entry (2 GiB). A 200 MB EPUB/DOCX
# of real content decompresses to a few hundred MB at most; 2 GiB leaves ample
# headroom for a legitimately large illustrated book while still refusing an
# archive that would exhaust memory.
_MAX_TOTAL_UNCOMPRESSED = 2 * 1024 * 1024 * 1024

# Maximum per-entry expansion ratio (uncompressed / compressed). Prose and XML
# compress perhaps 3-8x; images barely at all. A single entry expanding more
# than 200x is a bomb (a block of zeros compresses ~1000x). Only applied to
# entries whose declared uncompressed size exceeds ``_RATIO_MIN_UNCOMPRESSED``,
# so a tiny-but-very-compressible file (e.g. a 200-byte all-spaces stub) is not
# a false positive — it is too small to be a threat regardless of ratio.
_MAX_COMPRESSION_RATIO = 200.0
_RATIO_MIN_UNCOMPRESSED = 1 * 1024 * 1024  # 1 MiB


def check_zip_safety(
    path: Path,
    *,
    label: str = "archive",
    max_entries: int = _MAX_ZIP_ENTRIES,
    max_total_uncompressed: int = _MAX_TOTAL_UNCOMPRESSED,
    max_ratio: float = _MAX_COMPRESSION_RATIO,
    ratio_min_uncompressed: int = _RATIO_MIN_UNCOMPRESSED,
) -> None:
    """Refuse a ZIP-container file that looks like a resource-exhaustion bomb.

    Reads the central directory only — it never decompresses an entry. Safe to
    call on any ``.epub`` / ``.docx`` before handing it to ebooklib/python-docx.

    Args:
        path: The archive on disk.
        label: Human word for the file kind ("EPUB", "DOCX") used in messages.
        max_entries: Reject when the archive declares more entries than this.
        max_total_uncompressed: Reject when the summed declared uncompressed
            size exceeds this (bytes).
        max_ratio: Reject when any single sufficiently-large entry's
            uncompressed/compressed ratio exceeds this.
        ratio_min_uncompressed: Only ratio-check entries whose declared
            uncompressed size is at least this many bytes (avoids false
            positives on tiny, highly compressible stubs).

    Raises:
        ValueError: when a ceiling is exceeded. The message is user-facing and
            the CLI maps it to exit code 1.

    Notes:
        A file that is not a valid ZIP (truncated / corrupt) is NOT this
        function's concern — it returns quietly and lets the downstream parser
        raise its own friendly "corrupt / not a valid EPUB/.docx" error. The
        on-disk BYTE cap is enforced separately by each parser before this call.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError):
        # Malformed/truncated/unreadable: leave the friendly diagnosis to the
        # real parser (epub.read_epub / docx.Document both reframe BadZipFile).
        return

    entry_count = len(infos)
    if entry_count > max_entries:
        raise ValueError(
            f"{label} archive has too many entries ({entry_count:,}, limit is "
            f"{max_entries:,}). This looks like a resource-exhaustion ('zip "
            f"bomb') archive rather than a real book; refusing to open it."
        )

    total_uncompressed = 0
    for info in infos:
        file_size = info.file_size
        compress_size = info.compress_size
        total_uncompressed += file_size
        if total_uncompressed > max_total_uncompressed:
            raise ValueError(
                f"{label} archive decompresses to too much data "
                f"(over {max_total_uncompressed // (1024 * 1024)} MB "
                f"uncompressed, at entry {info.filename!r}). This looks like a "
                f"resource-exhaustion ('zip bomb') archive rather than a real "
                f"book; refusing to open it."
            )
        # Skip 0-byte stored entries (directories, empty files) safely: a 0
        # compressed size can't be a ratio, and a 0 uncompressed size is not a
        # threat.
        if compress_size <= 0 or file_size < ratio_min_uncompressed:
            continue
        ratio = file_size / compress_size
        if ratio > max_ratio:
            raise ValueError(
                f"{label} archive entry {info.filename!r} expands "
                f"{ratio:,.0f}x ({compress_size:,} bytes -> {file_size:,} "
                f"bytes, limit is {max_ratio:,.0f}x). This looks like a "
                f"resource-exhaustion ('zip bomb') archive rather than a real "
                f"book; refusing to open it."
            )
