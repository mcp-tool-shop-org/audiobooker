"""
Render cache manifest — tracks per-chapter WAV status for resume.

The manifest is the source-of-truth for what has been rendered.
It is atomically written after each chapter completes.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

logger = logging.getLogger("audiobooker.cache")

# v2 (wave-2 amend): render_params_hash now keys the TTS engine + its version
# and the output profile. Entries written by v1 were keyed without them, so a
# v1 manifest cannot prove its WAVs came from the engine that is about to run.
# Every v1 entry therefore misses on the hash comparison and re-renders once;
# the bump additionally stops an OLDER audiobooker from trusting a v2 manifest
# whose key schema it cannot reproduce (load_manifest refuses future versions).
#
# v3 (FEAT-PROD-003, phase 7): three audio-affecting inputs joined the keys.
#   chapter_text_hash    + utterance intensity (picks the SSML emphasis band)
#   render_params_hash   + emotion_preset (picks the emphasis MAP)
#                        + utterance_cache (picks per-utterance vs per-chapter
#                          synthesis, which is not the same waveform)
#   casting_hash         + speed / pitch_shift / emphasis per character, and
#                          per-chapter speaker scoping (FEAT-OUT-001)
# A v2 entry was written without them, so it cannot prove its WAV matches the
# render about to run. Every v2 entry misses once and re-renders — that cost
# is the correct one to pay: the alternative is what shipped before this
# bump, where switching to the 'literary' preset reported "Cached" on every
# chapter and handed back the 'neutral' audio.
#
# v4 (wave-5 amend): dropped narrator_pause_ms, dialogue_pause_ms, and
# sample_rate from render_params_hash (F-495d9640 / F-5055b6b8). They were
# inverse-Vary members — hashed but never consumed by TTS. v3 entries were
# written with the old formula, so they miss once.
MANIFEST_VERSION = 4
MANIFEST_FILENAME = "render_v1.json"

# FT-RENDER-P-004: the utterance-level incremental cache lives in its OWN
# namespaced manifest so the chapter-level cache (render_v1.json) is never
# touched, read, or rewritten by the opt-in utterance path. Old render_v1.json
# manifests therefore continue to load byte-identically — bumping the chapter
# MANIFEST_VERSION was deliberately avoided. The utterance manifest carries its
# own independent version line.
# v2 (wave-2 amend): utterance_hash now keys utterance_type and the
# per-speaker delivery knobs (speed / pitch_shift / emphasis), and
# UtteranceCacheEntry records size_bytes so a truncated WAV cannot be
# stitched back into a chapter. v1 entries were written without those, so
# they cannot prove their WAVs match the render about to run; every v1
# entry misses once. The bump also stops an older audiobooker from
# trusting a v2 manifest whose key schema it cannot reproduce.
UTTERANCE_MANIFEST_VERSION = 2
UTTERANCE_MANIFEST_FILENAME = "render_v2_utterance.json"


@dataclass
class ChapterCacheEntry:
    """One chapter's cache record."""
    chapter_index: int
    text_hash: str
    casting_hash: str
    render_params_hash: str
    wav_path: str
    duration_s: float = 0.0
    status: str = "pending"   # pending | ok | failed
    error_summary: str = ""
    created_at: str = ""
    # Byte size recorded at write time. 0 means "not recorded" (a manifest
    # written before this field existed), which falls back to the old
    # non-empty-only check rather than invalidating every legacy entry.
    size_bytes: int = 0

    def is_valid(self, text_hash: str, casting_hash: str, render_params_hash: str) -> bool:
        """Check if this entry is still valid (hashes match, WAV intact on disk)."""
        if self.status != "ok":
            return False
        if self.text_hash != text_hash:
            return False
        if self.casting_hash != casting_hash:
            return False
        if self.render_params_hash != render_params_hash:
            return False
        wav = Path(self.wav_path)
        # A stat() on a cache file can fail for reasons other than absence (an
        # I/O error, a network path that vanished, a permission change). Treat
        # any of those as "not reusable".
        #
        # There is deliberately NO separate exists() call here: Path.exists()
        # stats too, so a guard placed before the try lets exactly the errors
        # this block exists to catch escape instead. That is not theoretical —
        # it passed on Windows/CPython 3.14 and raised OSError(EIO) straight
        # out of is_valid() on Linux/3.12 in CI. stat() already raises
        # FileNotFoundError (an OSError) when the file is simply gone, so
        # absence is covered by the same guard.
        try:
            actual_size = wav.stat().st_size
        except FileNotFoundError:
            return False
        except OSError as e:
            logger.warning(f"Cached WAV could not be stat'd ({e}): {self.wav_path}")
            return False
        # F-RENDER-B-007: Verify file is non-empty
        if actual_size == 0:
            logger.warning(f"Cached WAV is empty (0 bytes): {self.wav_path}")
            return False
        # "Non-empty" does not mean "complete". A render killed by a full disk
        # or a hard power cut leaves a WAV with a valid header and half the
        # audio, which the old check happily reused forever. Compare against
        # the size recorded when the file was written.
        if self.size_bytes and actual_size != self.size_bytes:
            logger.warning(
                f"Cached WAV size changed since render "
                f"({actual_size} bytes on disk, {self.size_bytes} recorded) — "
                f"treating as truncated/corrupt: {self.wav_path}"
            )
            return False
        return True


@dataclass
class CacheManifest:
    """Top-level manifest for a render session."""
    version: int = MANIFEST_VERSION
    book_title: str = ""
    config_hash: str = ""
    chapters: list[ChapterCacheEntry] = field(default_factory=list)
    last_updated: str = ""
    # Voice asset provenance and synthetic-voice disclosure recorded for the
    # render session (additive, omitted when empty/None for backward compat).
    voice_provenance: dict[str, dict] = field(default_factory=dict)
    synthetic_voice_disclosure: Optional[bool] = None
    synthetic_voice_statement: str = ""
    _index: dict[int, int] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        """Build internal index for O(1) lookups."""
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        """Rebuild the chapter_index → list position mapping."""
        self._index = {entry.chapter_index: i for i, entry in enumerate(self.chapters)}

    def get_entry(self, chapter_index: int) -> Optional[ChapterCacheEntry]:
        """Find entry by chapter index (O(1) via internal dict index)."""
        pos = self._index.get(chapter_index)
        if pos is not None:
            return self.chapters[pos]
        return None

    def set_entry(self, entry: ChapterCacheEntry) -> None:
        """Insert or replace entry for a chapter index."""
        pos = self._index.get(entry.chapter_index)
        if pos is not None:
            self.chapters[pos] = entry
        else:
            self._index[entry.chapter_index] = len(self.chapters)
            self.chapters.append(entry)

    def ok_chapters(self) -> list[ChapterCacheEntry]:
        """Return entries with status='ok'."""
        return [e for e in self.chapters if e.status == "ok"]

    def failed_chapters(self) -> list[ChapterCacheEntry]:
        """Return entries with status='failed'."""
        return [e for e in self.chapters if e.status == "failed"]

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_index", None)
        if not self.voice_provenance:
            d.pop("voice_provenance", None)
        if self.synthetic_voice_disclosure is None:
            d.pop("synthetic_voice_disclosure", None)
        if not self.synthetic_voice_statement:
            d.pop("synthetic_voice_statement", None)
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict) -> "CacheManifest":
        chapters = [
            ChapterCacheEntry(**ch) for ch in data.get("chapters", [])
        ]
        return cls(
            version=data.get("version", MANIFEST_VERSION),
            book_title=data.get("book_title", ""),
            config_hash=data.get("config_hash", ""),
            chapters=chapters,
            last_updated=data.get("last_updated", ""),
            voice_provenance=data.get("voice_provenance", {}),
            synthetic_voice_disclosure=data.get("synthetic_voice_disclosure"),
            synthetic_voice_statement=data.get("synthetic_voice_statement", ""),
        )


# ---------------------------------------------------------------------------
# FT-RENDER-P-004: Utterance-level incremental cache manifest (namespaced)
# ---------------------------------------------------------------------------

@dataclass
class UtteranceCacheEntry:
    """One utterance's sub-cache record (FT-RENDER-P-004)."""
    utterance_hash: str
    wav_path: str
    duration_s: float = 0.0
    created_at: str = ""
    # Byte size recorded at write time. 0 means "not recorded" (a v1
    # manifest written before this field existed), which falls back to the
    # old non-empty-only check rather than invalidating every legacy entry.
    size_bytes: int = 0

    def is_valid(self) -> bool:
        """Valid when the WAV still exists on disk and matches size_bytes."""
        wav = Path(self.wav_path)
        # No separate exists() call — see ChapterCacheEntry.is_valid above:
        # exists() stats, so a guard before the try lets the very errors this
        # block catches escape. stat() covers absence via FileNotFoundError.
        try:
            actual_size = wav.stat().st_size
        except FileNotFoundError:
            return False
        except OSError as e:
            logger.warning(f"Cached utterance WAV could not be stat'd ({e}): {self.wav_path}")
            return False
        if actual_size == 0:
            logger.warning(f"Cached utterance WAV is empty (0 bytes): {self.wav_path}")
            return False
        # F-f0dd9a89: "non-empty" does not mean "complete". A kill mid-write
        # leaves a truncated WAV that the next incremental render would
        # stitch into the chapter. Compare against the size recorded when
        # the file was written, matching ChapterCacheEntry.
        if self.size_bytes and actual_size != self.size_bytes:
            logger.warning(
                f"Cached utterance WAV size changed since render "
                f"({actual_size} bytes on disk, {self.size_bytes} recorded) — "
                f"treating as truncated/corrupt: {self.wav_path}"
            )
            return False
        return True


@dataclass
class UtteranceCacheManifest:
    """
    FT-RENDER-P-004: per-chapter utterance sub-cache.

    Maps an utterance hash → its rendered WAV. Kept entirely separate from the
    chapter-level CacheManifest: it lives in its own file
    (render_v2_utterance.json) and carries its own version, so it can evolve
    without ever invalidating or rewriting the chapter cache.
    """
    version: int = UTTERANCE_MANIFEST_VERSION
    book_title: str = ""
    entries: list[UtteranceCacheEntry] = field(default_factory=list)
    last_updated: str = ""
    _index: dict[str, int] = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        self._index = {e.utterance_hash: i for i, e in enumerate(self.entries)}

    def get_entry(self, utterance_hash: str) -> Optional[UtteranceCacheEntry]:
        pos = self._index.get(utterance_hash)
        if pos is not None:
            return self.entries[pos]
        return None

    def set_entry(self, entry: UtteranceCacheEntry) -> None:
        pos = self._index.get(entry.utterance_hash)
        if pos is not None:
            self.entries[pos] = entry
        else:
            self._index[entry.utterance_hash] = len(self.entries)
            self.entries.append(entry)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_index", None)
        return d

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict) -> "UtteranceCacheManifest":
        entries = [UtteranceCacheEntry(**e) for e in data.get("entries", [])]
        return cls(
            version=data.get("version", UTTERANCE_MANIFEST_VERSION),
            book_title=data.get("book_title", ""),
            entries=entries,
            last_updated=data.get("last_updated", ""),
        )


def get_utterance_manifest_path(cache_root: Path, chapter_index: int) -> Path:
    """Per-chapter utterance manifest path (lives under manifests/)."""
    return (
        get_manifests_dir(cache_root)
        / f"chapter_{chapter_index:04d}_{UTTERANCE_MANIFEST_FILENAME}"
    )


def get_utterance_wav_dir(cache_root: Path, chapter_index: int) -> Path:
    """Per-chapter directory holding the individual utterance WAVs."""
    return get_chapters_dir(cache_root) / f"chapter_{chapter_index:04d}_utterances"


def load_utterance_manifest(manifest_path: Path) -> Optional[UtteranceCacheManifest]:
    """Load an utterance manifest. Returns None if missing or corrupt.

    A future-version manifest (version > UTTERANCE_MANIFEST_VERSION) is ignored
    rather than mis-read, mirroring the chapter loader's policy.

    A missing live file is recovered from ``<name>.json.bak`` when present
    (F-77b04dca — same interrupted-save shape as load_manifest / CACHE-A-003).
    """
    if not _recover_live_from_bak(manifest_path):
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = UtteranceCacheManifest.from_dict(data)
        if manifest.version > UTTERANCE_MANIFEST_VERSION:
            logger.warning(
                f"Utterance manifest version {manifest.version} > supported "
                f"{UTTERANCE_MANIFEST_VERSION}; ignoring utterance cache"
            )
            return None
        return manifest
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.warning(f"Corrupt utterance manifest at {manifest_path}: {e}")
        return None


def save_utterance_manifest(
    manifest: UtteranceCacheManifest, manifest_path: Path
) -> None:
    """Atomically write an utterance manifest (tmp → rename via .bak)."""
    manifest.last_updated = datetime.now(timezone.utc).isoformat()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_path = manifest_path.with_suffix(".json.tmp")
    bak_path = manifest_path.with_suffix(".json.bak")
    tmp_path.write_text(manifest.to_json(), encoding="utf-8")

    try:
        if manifest_path.exists():
            if bak_path.exists():
                bak_path.unlink()
            os.rename(str(manifest_path), str(bak_path))
        os.rename(str(tmp_path), str(manifest_path))
        if bak_path.exists():
            bak_path.unlink()
    except OSError:
        if not manifest_path.exists() and bak_path.exists():
            os.rename(str(bak_path), str(manifest_path))
        raise


# ---------------------------------------------------------------------------
# Atomic I/O
# ---------------------------------------------------------------------------

def _recover_live_from_bak(manifest_path: Path) -> bool:
    """Restore ``manifest_path`` from ``.json.bak`` after an interrupted save.

    ``save_manifest`` / ``save_utterance_manifest`` rename live → bak before
    tmp → live. A crash between those two leaves no live file. Returns True
    iff a live file exists after the attempt (already present, or recovered).
    """
    if manifest_path.exists():
        return True
    bak_path = manifest_path.with_suffix(".json.bak")
    if not bak_path.exists():
        return False
    try:
        os.rename(str(bak_path), str(manifest_path))
        logger.warning(
            f"Recovered manifest from backup after interrupted save: {bak_path}"
        )
        return True
    except OSError as e:
        logger.warning(f"Failed to recover manifest from {bak_path}: {e}")
        return False


def load_manifest(manifest_path: Path) -> Optional[CacheManifest]:
    """Load manifest from disk. Returns None if missing or corrupt."""
    # CACHE-A-003: save_manifest moves the live manifest to <name>.json.bak
    # before renaming the new tmp into place. A hard crash between those two
    # renames leaves the live manifest missing but the .bak intact. Recover
    # from it so the whole cache isn't orphaned.
    if not _recover_live_from_bak(manifest_path):
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = CacheManifest.from_dict(data)
        if manifest.version > MANIFEST_VERSION:
            logger.warning(
                f"Manifest version {manifest.version} > supported {MANIFEST_VERSION}; ignoring cache"
            )
            return None
        return manifest
    except (json.JSONDecodeError, KeyError, TypeError) as e:
        logger.warning(f"Corrupt manifest at {manifest_path}: {e}")
        return None


def save_manifest(manifest: CacheManifest, manifest_path: Path) -> None:
    """Atomically write manifest (write tmp → rename via .bak for crash safety)."""
    manifest.last_updated = datetime.now(timezone.utc).isoformat()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    # F-RENDER-B-006: Log manifest saves
    logger.debug(
        f"Saving manifest: {manifest_path} "
        f"({len(manifest.ok_chapters())} ok, {len(manifest.failed_chapters())} failed)"
    )

    tmp_path = manifest_path.with_suffix(".json.tmp")
    bak_path = manifest_path.with_suffix(".json.bak")
    tmp_path.write_text(manifest.to_json(), encoding="utf-8")

    try:
        # On Windows, rename fails if target exists. Use .bak to avoid
        # the gap between unlink() and rename() where a crash loses data.
        if manifest_path.exists():
            # Move existing to .bak (safe — old data preserved)
            if bak_path.exists():
                bak_path.unlink()
            os.rename(str(manifest_path), str(bak_path))
        # Move .tmp to target
        os.rename(str(tmp_path), str(manifest_path))
        # Success — remove .bak
        if bak_path.exists():
            bak_path.unlink()
    except OSError:
        # If target is missing and .bak exists, recover from .bak
        if not manifest_path.exists() and bak_path.exists():
            os.rename(str(bak_path), str(manifest_path))
        raise


# ---------------------------------------------------------------------------
# Cache directory layout
# ---------------------------------------------------------------------------

def get_cache_root(project_dir: Path) -> Path:
    """<project_dir>/.audiobooker/cache/"""
    return project_dir / ".audiobooker" / "cache"


def get_chapters_dir(cache_root: Path) -> Path:
    return cache_root / "chapters"


def get_manifests_dir(cache_root: Path) -> Path:
    return cache_root / "manifests"


def get_chapter_wav_path(cache_root: Path, chapter_index: int) -> Path:
    return get_chapters_dir(cache_root) / f"chapter_{chapter_index:04d}.wav"


def get_manifest_path(cache_root: Path) -> Path:
    return get_manifests_dir(cache_root) / MANIFEST_FILENAME
