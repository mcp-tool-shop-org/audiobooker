"""Pure-stdlib MCP (Model Context Protocol) JSON-RPC 2.0 stdio server for Audiobooker.

Exposes 7 focused, non-interactive audiobook generation & inspection tools over
JSON-RPC 2.0 stdio (`audiobooker mcp`) with zero external ASGI or SDK dependencies,
running out of the box on Python 3.10-3.12 and pairing cleanly with Tool Compass.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, BinaryIO, Callable, Optional

from audiobooker import AudiobookProject, __version__
from audiobooker import formats as audio_formats
from audiobooker.casting.dialogue import compile_report
from audiobooker.casting.voice_registry import (
    VoiceBackendIncompatibleError,
    get_available_voices,
)
from audiobooker.casting.voice_suggester import (
    DefaultVoiceRegistry,
    VoiceSuggester,
    _get_voice_info,
)
from audiobooker.language.profile import get_profile
from audiobooker.models import ProjectConfig, portable_path

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
)
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # 16 MiB cap per inbound JSON-RPC message

_READ_ONLY_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_COMPILE_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_RENDER_ANNOTATIONS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "audiobooker_diagnose",
        "description": (
            "Inspect Audiobooker environment readiness: Python runtime, EPUB/PDF/DOCX "
            "parsers, voice-soundboard TTS voice catalog, VOICE_SOUNDBOARD_TTS_URL "
            "endpoint status, FFmpeg/ffprobe availability, and reachable audiobook formats."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_voices",
        "description": (
            "List and filter available TTS voices across Kokoro's 52+ multi-locale "
            "catalog (or a named TTS engine) by gender, accent, language code, or search query."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "gender": {
                    "type": "string",
                    "enum": ["male", "female"],
                    "description": "Optional gender filter ('male' or 'female').",
                },
                "accent": {
                    "type": "string",
                    "description": "Optional accent filter (e.g. 'american', 'british', 'japanese').",
                },
                "language": {
                    "type": "string",
                    "description": "Optional language prefix filter (e.g. 'en', 'ja', 'zh', 'es', 'fr', 'hi', 'it', 'pt').",
                },
                "query": {
                    "type": "string",
                    "description": "Substring search across voice ID, display name, style, accent, and tags.",
                },
                "engine": {
                    "type": "string",
                    "description": "Optional registered TTS engine name (defaults to 'voice-soundboard').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_inspect_book",
        "description": (
            "Parse a book source (EPUB, TXT, Markdown, PDF, DOCX, or chapter folder) in memory "
            "and return title, author, chapter list, word counts, and estimated audiobook "
            "duration without writing any project files."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_path": {
                    "type": "string",
                    "description": "Path to the book file (EPUB, TXT, MD, PDF, DOCX) or folder of chapter files.",
                },
                "lang": {
                    "type": "string",
                    "default": "en",
                    "description": "Language code for chapter/dialogue heuristics (default: 'en').",
                },
                "chapter_delimiter": {
                    "type": "string",
                    "description": "Optional custom regex to split chapters for TXT/MD sources.",
                },
                "force_text": {
                    "type": "boolean",
                    "default": False,
                    "description": "Force plain-text extraction on PDFs that appear scanned/image-only.",
                },
            },
            "required": ["source_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_suggest_casting",
        "description": (
            "Analyze dialogue speakers in a book or .audiobooker project in memory and "
            "return ranked multi-voice casting recommendations from the 52+ voice catalog."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to an existing .audiobooker project OR a source book (EPUB/TXT/MD/PDF/DOCX/folder).",
                },
                "lang": {
                    "type": "string",
                    "default": "en",
                    "description": "Language code when parsing a raw source book (default: 'en').",
                },
                "top_n": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 3,
                    "description": "Number of ranked candidate voices per speaker (1-10, default: 3).",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_compile_project",
        "description": (
            "Create or compile an .audiobooker project (dialogue detection, speaker attribution, "
            "emotion inference, and optional auto-casting) and return chapter, speaker, and "
            "attribution quality metrics."
        ),
        "annotations": dict(_COMPILE_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_path": {
                    "type": "string",
                    "description": "Source book file (EPUB/TXT/MD/PDF/DOCX/folder) when creating a new project.",
                },
                "project_path": {
                    "type": "string",
                    "description": "Target .audiobooker project file path (derived beside source_path if omitted).",
                },
                "lang": {
                    "type": "string",
                    "default": "en",
                    "description": "Language code when creating from source_path (default: 'en').",
                },
                "emotion_preset": {
                    "type": "string",
                    "enum": ["neutral", "literary", "dramatic", "children"],
                    "description": "Optional emotion inference & SSML emphasis preset pack.",
                },
                "auto_cast": {
                    "type": "boolean",
                    "default": True,
                    "description": "Auto-assign top recommended voices to uncast dialogue speakers (default: true).",
                },
                "cast": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Optional explicit {speaker_name: voice_id} overrides.",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Allow replacing an existing .audiobooker file when creating from source_path.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_project_status",
        "description": (
            "Inspect an .audiobooker project's chapters, casting table, render cache manifest, "
            "and unattributed / low-confidence dialogue review counts."
        ),
        "annotations": dict(_READ_ONLY_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to the .audiobooker project file.",
                },
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "audiobooker_render",
        "description": (
            "Render selected chapters or a full audiobook (M4B, MP3, Opus, FLAC, WAV, or ACX retail "
            "mastering), or run a zero-spend dry-run plan, returning a structured RenderSummary."
        ),
        "annotations": dict(_RENDER_ANNOTATIONS),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to the .audiobooker project file.",
                },
                "output_path": {
                    "type": "string",
                    "description": "Optional output audiobook path (defaults to <title>.<format> beside project).",
                },
                "chapters": {
                    "type": "string",
                    "description": "Optional 1-based chapter range filter, e.g. '1-3,5'.",
                },
                "dry_run": {
                    "type": "boolean",
                    "default": False,
                    "description": "Preview chapters, cache hits, cast, and pre-spend gates without synthesizing audio.",
                },
                "format": {
                    "type": "string",
                    "enum": ["m4b", "mp3", "opus", "flac", "wav"],
                    "description": "Output audiobook container format (defaults to project config, usually 'm4b').",
                },
                "engine": {
                    "type": "string",
                    "description": "Optional TTS engine name override (defaults to 'voice-soundboard').",
                },
                "acx": {
                    "type": "boolean",
                    "default": False,
                    "description": "Master output to the ACX retail audiobook spec (-20 LUFS, 192k).",
                },
                "normalize": {
                    "type": "boolean",
                    "default": False,
                    "description": "Apply EBU R128 loudness normalization (-16 LUFS).",
                },
                "no_resume": {
                    "type": "boolean",
                    "default": False,
                    "description": "Force full re-render instead of reusing cached chapter audio.",
                },
                "force": {
                    "type": "boolean",
                    "default": False,
                    "description": "Bypass uncast-speaker and failed-attribution pre-spend gates.",
                },
                "jobs": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 16,
                    "default": 1,
                    "description": "Number of parallel chapter render workers (default: 1).",
                },
            },
            "required": ["project_path"],
            "additionalProperties": False,
        },
    },
]


def _check_optional_import(module_name: str) -> bool:
    try:
        __import__(module_name)
        return True
    except Exception:
        return False


def _load_project_from_source(
    source_path: Path,
    *,
    lang: str = "en",
    chapter_delimiter: Optional[str] = None,
    force_text: bool = False,
) -> AudiobookProject:
    """Parse any supported book source into an in-memory AudiobookProject without saving."""
    if not source_path.exists():
        raise FileNotFoundError(f"Source book not found: {source_path}")

    config = ProjectConfig(language_code=lang)
    if source_path.is_dir():
        return AudiobookProject.from_folder(source_path, config=config)

    ext = source_path.suffix.lower()
    if ext == ".epub":
        return AudiobookProject.from_epub(source_path, config=config)
    if ext == ".pdf":
        return AudiobookProject.from_pdf(
            source_path, config=config, force_text=force_text
        )
    if ext == ".docx":
        return AudiobookProject.from_docx(source_path, config=config)
    if ext in (".txt", ".md", ".markdown", ".text"):
        return AudiobookProject.from_text(
            source_path, config=config, chapter_delimiter=chapter_delimiter
        )
    raise ValueError(
        f"Unsupported source extension {ext!r} for {source_path.name}. "
        "Supported: .epub, .pdf, .docx, .txt, .md, or a folder of chapter files."
    )


def _derive_default_project_path(source_path: Path) -> Path:
    if source_path.is_dir():
        return source_path.parent / f"{source_path.name}.audiobooker"
    return source_path.with_suffix(".audiobooker")


def _safe_display_path(path: Optional[Path | str], anchor: Optional[Path] = None) -> Optional[str]:
    """Encode paths via portable_path so user home-directory account names never leak."""
    if path is None:
        return None
    return portable_path(Path(path), anchor)


def _uncast_dialogue_counts(project: AudiobookProject, chapters: list[Any]) -> dict[str, int]:
    from audiobooker.models import UtteranceType

    counts: dict[str, int] = {}
    for ch in chapters:
        if getattr(ch, "skip", False):
            continue
        for utt in getattr(ch, "utterances", []) or []:
            if utt.utterance_type != UtteranceType.DIALOGUE:
                continue
            speaker = utt.speaker
            if not speaker or speaker == "unknown":
                continue
            key = project.casting.normalize_key(speaker)
            if key in project.casting.characters or project.casting.resolve_alias(speaker):
                continue
            counts[speaker] = counts.get(speaker, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


# ---------------------------------------------------------------------------
# Tool Handlers
# ---------------------------------------------------------------------------


def _tool_diagnose(_args: dict[str, Any]) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    missing_required: list[str] = []
    all_ok = True

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)
    checks.append(
        {
            "check": "python_version",
            "status": "ok" if py_ok else "fail",
            "value": py_ver,
            "hint": None if py_ok else "audiobooker requires Python 3.10+",
        }
    )
    if not py_ok:
        all_ok = False
        missing_required.append("Python 3.10+")

    if _check_optional_import("ebooklib"):
        checks.append({"check": "dep.ebooklib", "status": "ok", "value": "installed", "hint": None})
    else:
        checks.append(
            {
                "check": "dep.ebooklib",
                "status": "fail",
                "value": "missing",
                "hint": "pip install ebooklib",
            }
        )
        all_ok = False
        missing_required.append("ebooklib")

    has_pdf = _check_optional_import("pymupdf") or _check_optional_import("fitz")
    checks.append(
        {
            "check": "dep.pymupdf",
            "status": "ok" if has_pdf else "info",
            "value": "installed" if has_pdf else "not installed",
            "hint": None if has_pdf else "pip install 'audiobooker-ai[pdf]'",
        }
    )

    has_docx = _check_optional_import("docx")
    checks.append(
        {
            "check": "dep.python-docx",
            "status": "ok" if has_docx else "info",
            "value": "installed" if has_docx else "not installed",
            "hint": None if has_docx else "pip install 'audiobooker-ai[docx]'",
        }
    )

    tts_url = (os.environ.get("VOICE_SOUNDBOARD_TTS_URL") or "").strip()
    try:
        voices = get_available_voices()
        checks.append(
            {
                "check": "voice_engine",
                "status": "ok",
                "value": f"{len(voices)} voices available",
                "hint": None,
            }
        )
        voice_engine_ok = True
    except VoiceBackendIncompatibleError as exc:
        checks.append(
            {
                "check": "voice_engine",
                "status": "fail",
                "value": f"incompatible ({exc.module})",
                "hint": "pip install 'voice-soundboard>=2.5.10,<3.0'",
            }
        )
        all_ok = False
        voice_engine_ok = bool(tts_url)
        if not voice_engine_ok:
            missing_required.append("voice engine (voice-soundboard>=2.5.10)")
    except ImportError:
        if tts_url:
            checks.append(
                {
                    "check": "voice_engine",
                    "status": "ok",
                    "value": "remote HTTP TTS endpoint configured",
                    "hint": None,
                }
            )
            voice_engine_ok = True
        else:
            checks.append(
                {
                    "check": "voice_engine",
                    "status": "info",
                    "value": "not installed",
                    "hint": "pip install 'audiobooker-ai[render]'",
                }
            )
            voice_engine_ok = False
            missing_required.append("voice engine (voice-soundboard)")

    ffmpeg_found = shutil.which("ffmpeg") is not None
    checks.append(
        {
            "check": "ffmpeg",
            "status": "ok" if ffmpeg_found else "info",
            "value": "available" if ffmpeg_found else "not found",
            "hint": None if ffmpeg_found else "Install ffmpeg on PATH for M4B/MP3/WAV assembly",
        }
    )
    if not ffmpeg_found:
        missing_required.append("ffmpeg")

    ffprobe_found = shutil.which("ffprobe") is not None
    checks.append(
        {
            "check": "ffprobe",
            "status": "ok" if ffprobe_found else "info",
            "value": "available" if ffprobe_found else "not found",
            "hint": None if ffprobe_found else "Install ffprobe (bundled with ffmpeg)",
        }
    )

    checks.append(
        {
            "check": "audiobooker_version",
            "status": "ok",
            "value": __version__,
            "hint": None,
        }
    )

    reachable_formats = (
        list(audio_formats.BOOK_FORMATS) if (voice_engine_ok and ffmpeg_found) else []
    )
    return {
        "ok": all_ok,
        "ready": not missing_required,
        "version": __version__,
        "missing_required": missing_required,
        "reachable_formats": reachable_formats,
        "checks": checks,
    }


def _tool_voices(args: dict[str, Any]) -> dict[str, Any]:
    engine_name = (str(args.get("engine") or "").strip()) or None
    gender_filter = (str(args.get("gender") or "").strip().lower()) or None
    accent_filter = (str(args.get("accent") or "").strip().lower()) or None
    lang_filter = (str(args.get("language") or "").strip().lower()) or None
    query_filter = (str(args.get("query") or "").strip().lower()) or None

    engine_obj = None
    if engine_name:
        from audiobooker.renderer.engine import get_default_engine

        engine_obj = get_default_engine(engine_name)

    source = "engine"
    try:
        raw_voices = get_available_voices(engine=engine_obj)
    except ImportError:
        raw_voices = set(DefaultVoiceRegistry().list_voices())
        source = "builtin-catalog"

    voice_ids = sorted(str(v) for v in raw_voices if v)
    entries: list[dict[str, Any]] = []
    for vid in voice_ids:
        info = _get_voice_info(vid)
        if gender_filter and info.gender.lower() != gender_filter:
            continue
        if accent_filter and accent_filter not in info.accent.lower():
            continue
        if lang_filter:
            v_lang = (info.language or "").lower()
            if not (v_lang == lang_filter or v_lang.startswith(f"{lang_filter}-")):
                continue
        if query_filter:
            haystack = " ".join(
                [vid, info.name, info.gender, info.accent, info.style, info.language, *info.tags]
            ).lower()
            if query_filter not in haystack:
                continue
        entries.append(
            {
                "voice_id": vid,
                "name": info.name or vid,
                "gender": info.gender,
                "accent": info.accent,
                "style": info.style,
                "language": info.language or "en",
                "tags": list(info.tags),
            }
        )

    return {
        "engine": engine_name or "voice-soundboard",
        "source": source,
        "total_available": len(voice_ids),
        "count": len(entries),
        "voices": entries,
    }


def _tool_inspect_book(args: dict[str, Any]) -> dict[str, Any]:
    raw_source = str(args.get("source_path") or "").strip()
    if not raw_source:
        raise ValueError("'source_path' is required.")
    lang = str(args.get("lang") or "en").strip() or "en"
    chapter_delimiter = args.get("chapter_delimiter")
    if chapter_delimiter is not None:
        chapter_delimiter = str(chapter_delimiter)
    force_text = bool(args.get("force_text", False))

    source_path = Path(raw_source)
    project = _load_project_from_source(
        source_path,
        lang=lang,
        chapter_delimiter=chapter_delimiter,
        force_text=force_text,
    )
    anchor = source_path.resolve().parent if source_path.exists() else None
    chapters_info = [
        {
            "index": ch.index,
            "number": ch.index + 1,
            "title": ch.title,
            "word_count": ch.word_count,
            "estimated_duration_minutes": round(ch.estimated_duration_minutes, 2),
        }
        for ch in project.chapters
    ]
    return {
        "source": _safe_display_path(source_path, anchor),
        "title": project.title,
        "author": project.author,
        "language": project.config.language_code,
        "chapter_count": len(project.chapters),
        "total_words": project.total_words,
        "estimated_duration_minutes": round(project.estimated_duration_minutes, 1),
        "chapters": chapters_info,
    }


def _tool_suggest_casting(args: dict[str, Any]) -> dict[str, Any]:
    raw_path = str(args.get("path") or "").strip()
    if not raw_path:
        raise ValueError("'path' is required.")
    lang = str(args.get("lang") or "en").strip() or "en"
    top_n_raw = args.get("top_n", 3)
    if isinstance(top_n_raw, bool) or not isinstance(top_n_raw, int) or not (1 <= top_n_raw <= 10):
        raise ValueError("'top_n' must be an integer between 1 and 10.")

    target = Path(raw_path)
    if not target.exists():
        raise FileNotFoundError(f"Path not found: {target}")

    if target.is_file() and target.suffix.lower() == ".audiobooker":
        project = AudiobookProject.load(target)
    else:
        project = _load_project_from_source(target, lang=lang)

    # Compile in memory without mutating disk if chapters are uncompiled.
    from copy import copy

    compiled_chapters = []
    if all(ch.is_compiled for ch in project.chapters if not ch.skip):
        compiled_chapters = [ch for ch in project.chapters if not ch.skip]
    else:
        dry_map = project.compile(dry_run=True) or {}
        for ch in project.chapters:
            if ch.skip:
                continue
            sc = copy(ch)
            sc.utterances = dry_map.get(ch.index, [])
            compiled_chapters.append(sc)

    speaker_lines: dict[str, int] = {}
    speaker_samples: dict[str, list[str]] = {}
    speaker_order: list[str] = ["narrator"]
    for ch in compiled_chapters:
        for utt in ch.utterances:
            sp = utt.speaker or "narrator"
            if sp == "unknown":
                continue
            speaker_lines[sp] = speaker_lines.get(sp, 0) + 1
            samples = speaker_samples.setdefault(sp, [])
            if len(samples) < 8 and utt.text:
                samples.append(utt.text)
            if sp not in speaker_order and sp.lower() not in ("narrator", "narration"):
                speaker_order.append(sp)

    already_cast: dict[str, str] = {}
    for key, char in project.casting.characters.items():
        if char.voice:
            already_cast[key] = char.voice

    suggester = VoiceSuggester(
        max_suggestions=top_n_raw,
        profile=get_profile(project.config.language_code),
    )
    # Rank across all detected speakers while keeping diversity across picks
    all_suggestions = suggester.suggest_all(
        speaker_order,
        speaker_utterances=speaker_samples,
        already_cast={},
    )

    speakers_out: list[dict[str, Any]] = []
    for item in all_suggestions:
        norm_key = project.casting.normalize_key(item.speaker)
        current_char = project.casting.characters.get(norm_key) or project.casting.resolve_alias(
            item.speaker
        )
        speakers_out.append(
            {
                "speaker": item.speaker,
                "line_count": speaker_lines.get(item.speaker, 0),
                "currently_cast": current_char.voice if current_char else None,
                "recommended_voice": item.top.voice_id if item.top else None,
                "suggestions": [
                    {
                        "voice_id": s.voice_id,
                        "score": round(s.score, 3),
                        "reason": s.reason,
                        "tags": list(s.tags),
                        "low_confidence": s.low_confidence,
                    }
                    for s in item.suggestions
                ],
            }
        )

    return {
        "title": project.title,
        "language": project.config.language_code,
        "total_speakers": len(speakers_out),
        "speakers": speakers_out,
    }


def _tool_compile_project(args: dict[str, Any]) -> dict[str, Any]:
    raw_source = str(args.get("source_path") or "").strip() or None
    raw_project = str(args.get("project_path") or "").strip() or None
    if not raw_source and not raw_project:
        raise ValueError("Provide 'source_path' (to create & compile) or 'project_path' (to compile existing).")

    lang = str(args.get("lang") or "en").strip() or "en"
    emotion_preset = args.get("emotion_preset")
    auto_cast = bool(args.get("auto_cast", True))
    overwrite = bool(args.get("overwrite", False))
    cast_overrides = args.get("cast") or {}
    if not isinstance(cast_overrides, dict):
        raise ValueError("'cast' must be an object mapping speaker names to voice IDs.")

    if raw_source:
        src = Path(raw_source)
        dest = Path(raw_project) if raw_project else _derive_default_project_path(src)
        if dest.exists() and not overwrite:
            raise ValueError(
                f"Project file already exists: {dest.name}. Pass overwrite=true or omit source_path to recompile it."
            )
        project = _load_project_from_source(src, lang=lang)
    else:
        assert raw_project is not None
        dest = Path(raw_project)
        project = AudiobookProject.load(dest)

    if emotion_preset is not None:
        preset_str = str(emotion_preset).strip()
        if preset_str not in ("neutral", "literary", "dramatic", "children"):
            raise ValueError(f"Invalid emotion_preset {preset_str!r}.")
        project.config.emotion_preset = preset_str

    for speaker_name, voice_id in cast_overrides.items():
        if speaker_name and voice_id:
            project.cast(str(speaker_name), str(voice_id))

    project.compile()

    if auto_cast:
        uncast = list(project.get_uncast_speakers())
        if uncast:
            speaker_samples: dict[str, list[str]] = {}
            for ch in project.chapters:
                if ch.skip:
                    continue
                for utt in ch.utterances:
                    if utt.speaker in uncast:
                        bucket = speaker_samples.setdefault(utt.speaker, [])
                        if len(bucket) < 8 and utt.text:
                            bucket.append(utt.text)
            already = {
                k: c.voice for k, c in project.casting.characters.items() if c.voice
            }
            suggester = VoiceSuggester(
                max_suggestions=1,
                profile=get_profile(project.config.language_code),
            )
            for res in suggester.suggest_all(
                uncast, speaker_utterances=speaker_samples, already_cast=already
            ):
                if res.top:
                    project.cast(res.speaker, res.top.voice_id)
                    already[project.casting.normalize_key(res.speaker)] = res.top.voice_id

    project.save(dest)
    active_chapters = [ch for ch in project.chapters if not ch.skip]
    report = compile_report(active_chapters, project.casting)
    anchor = dest.resolve().parent

    return {
        "project_path": _safe_display_path(dest, anchor),
        "title": project.title,
        "author": project.author,
        "language": project.config.language_code,
        "emotion_preset": project.config.emotion_preset,
        "chapter_count": len(project.chapters),
        "total_words": project.total_words,
        "total_utterances": report["total_utterances"],
        "total_dialogue": report["total_dialogue"],
        "total_narration": report["total_narration"],
        "attribution_quality": report["attribution_quality"],
        "dialogue_unknown_rate": round(report["dialogue_unknown_rate"], 4),
        "dialogue_unverified_rate": round(report["dialogue_unverified_rate"], 4),
        "casting": dict(sorted(project.casting.get_voice_mapping().items())),
        "uncast_speakers": list(project.get_uncast_speakers()),
        "speaker_line_counts": report["speaker_line_counts"],
        "emotion_distribution": report["emotion_distribution"],
    }


def _tool_project_status(args: dict[str, Any]) -> dict[str, Any]:
    from audiobooker.renderer.cache_manifest import (
        get_cache_root,
        get_manifest_path,
        load_manifest,
    )

    raw_project = str(args.get("project_path") or "").strip()
    if not raw_project:
        raise ValueError("'project_path' is required.")
    proj_path = Path(raw_project)
    project = AudiobookProject.load(proj_path)
    anchor = proj_path.resolve().parent

    cache_root = get_cache_root(proj_path.parent)
    cache_exists = cache_root.exists()
    ok_count = 0
    failed_count = 0
    last_render: Optional[str] = None
    cache_bytes = 0
    if cache_exists:
        manifest = load_manifest(get_manifest_path(cache_root))
        if manifest:
            ok_count = len(manifest.ok_chapters())
            failed_count = len(manifest.failed_chapters())
            last_render = manifest.last_updated or None
        for entry in cache_root.rglob("*"):
            if entry.is_file():
                try:
                    cache_bytes += entry.stat().st_size
                except OSError:
                    pass

    active_chapters = [ch for ch in project.chapters if not ch.skip]
    compiled = all(ch.is_compiled for ch in active_chapters) if active_chapters else False
    report = compile_report(active_chapters, project.casting) if compiled else None

    return {
        "project_path": _safe_display_path(proj_path, anchor),
        "title": project.title,
        "author": project.author,
        "language": project.config.language_code,
        "output_format": project.config.output_format,
        "chapter_count": len(project.chapters),
        "active_chapters": len(active_chapters),
        "total_words": project.total_words,
        "estimated_duration_minutes": round(project.estimated_duration_minutes, 1),
        "compiled": compiled,
        "casting": [
            {
                "name": char.name,
                "voice": char.voice,
                "emotion": char.emotion,
                "speed": char.speed,
                "aliases": list(char.aliases),
            }
            for char in project.casting.characters.values()
        ],
        "uncast_speakers": list(project.get_uncast_speakers()),
        "cache": {
            "exists": cache_exists,
            "rendered_cached": ok_count,
            "failed": failed_count,
            "pending": max(0, len(active_chapters) - ok_count - failed_count),
            "cache_bytes": cache_bytes,
            "last_render": last_render,
        },
        "review": (
            {
                "attribution_quality": report["attribution_quality"],
                "total_dialogue": report["total_dialogue"],
                "unattributed_dialogue_count": report["total_dialogue_unknown"],
                "low_confidence_dialogue_count": report["total_low_confidence"],
                "dialogue_unknown_rate": round(report["dialogue_unknown_rate"], 4),
                "dialogue_unverified_rate": round(report["dialogue_unverified_rate"], 4),
                "top_unattributed": report["top_unattributed"],
            }
            if report is not None
            else None
        ),
        "chapters": [
            {
                "index": ch.index,
                "number": ch.index + 1,
                "title": ch.title,
                "word_count": ch.word_count,
                "utterance_count": len(ch.utterances),
                "excluded": ch.skip,
                "rendered": ch.is_rendered,
                "duration_seconds": round(ch.duration_seconds, 2),
            }
            for ch in project.chapters
        ],
    }


def _tool_render(args: dict[str, Any]) -> dict[str, Any]:
    from audiobooker.project import _sanitize_filename
    from audiobooker.renderer.engine import (
        filter_chapters_by_selection,
        get_default_engine,
        render_project_detailed,
    )

    raw_project = str(args.get("project_path") or "").strip()
    if not raw_project:
        raise ValueError("'project_path' is required.")
    proj_path = Path(raw_project)
    project = AudiobookProject.load(proj_path)
    anchor = proj_path.resolve().parent

    fmt = str(args.get("format") or project.config.output_format).strip().lower()
    if fmt not in audio_formats.BOOK_FORMATS:
        raise ValueError(
            f"Invalid output format {fmt!r}. Supported: {', '.join(audio_formats.BOOK_FORMATS)}."
        )

    acx = bool(args.get("acx", False))
    normalize = bool(args.get("normalize", False))
    dry_run = bool(args.get("dry_run", False))
    no_resume = bool(args.get("no_resume", False))
    force = bool(args.get("force", False))
    chapters_range = (str(args.get("chapters") or "").strip()) or None
    engine_name = (str(args.get("engine") or "").strip()) or None
    jobs_raw = args.get("jobs", 1)
    if isinstance(jobs_raw, bool) or not isinstance(jobs_raw, int) or not (1 <= jobs_raw <= 16):
        raise ValueError("'jobs' must be an integer between 1 and 16.")

    raw_output = (str(args.get("output_path") or "").strip()) or None
    output_path = (
        Path(raw_output)
        if raw_output
        else proj_path.parent / f"{_sanitize_filename(project.title)}.{fmt}"
    )
    output_profile = "acx" if acx else project.config.output_profile
    selected_chapters = filter_chapters_by_selection(
        list(project.chapters), include_ranges=chapters_range
    )
    active_selected = [ch for ch in selected_chapters if not ch.skip]
    if not active_selected:
        raise ValueError("No active chapters matched the requested selection.")

    if dry_run:
        # Compile selected chapters in memory only (no disk mutation, zero TTS spend).
        from copy import copy

        scratch_selected = []
        for ch in active_selected:
            if ch.is_compiled:
                scratch_selected.append(ch)
            else:
                sc = copy(ch)
                project.compile_chapter(ch.index)
                sc.utterances = list(ch.utterances)
                ch.utterances = []
                scratch_selected.append(sc)

        report = compile_report(scratch_selected, project.casting)
        offenders = _uncast_dialogue_counts(project, scratch_selected)
        attr_quality = report.get("attribution_quality") or "ok"
        would_refuse = (not force) and (bool(offenders) or attr_quality == "failed")
        return {
            "dry_run": True,
            "title": project.title,
            "output_path": _safe_display_path(output_path, anchor),
            "format": fmt,
            "output_profile": output_profile,
            "engine": engine_name or project.config.tts_engine or "voice-soundboard",
            "resume": not no_resume,
            "selected_chapter_count": len(active_selected),
            "chapters": [
                {
                    "index": ch.index,
                    "number": ch.index + 1,
                    "title": ch.title,
                    "word_count": ch.word_count,
                }
                for ch in active_selected
            ],
            "cast": dict(sorted(project.casting.get_voice_mapping().items())),
            "uncast_dialogue_speakers": offenders,
            "attribution_quality": attr_quality,
            "would_refuse": would_refuse,
        }

    # Live render path: compile any uncompiled selected chapters and enforce pre-spend gates
    for ch in active_selected:
        if not ch.is_compiled:
            project.compile_chapter(ch.index)

    if not force:
        offenders = _uncast_dialogue_counts(project, active_selected)
        if offenders:
            names = ", ".join(f"{k} ({v} lines)" for k, v in offenders.items())
            raise ValueError(
                f"Refusing render: uncast dialogue speakers detected ({names}). "
                "Cast voices first or pass force=true."
            )
        report = compile_report(active_selected, project.casting)
        if report.get("attribution_quality") == "failed":
            raise ValueError(
                "Refusing render: dialogue attribution_quality is 'failed' "
                f"(dialogue_unverified_rate={report['dialogue_unverified_rate']:.2%}). "
                "Review attributions or pass force=true."
            )

    engine_obj = get_default_engine(engine_name) if engine_name else None
    if project.config.validate_voices_on_render:
        project._validate_voices(engine=engine_obj)

    orig_chapters = project.chapters
    try:
        if chapters_range:
            project.chapters = selected_chapters
        with project._global_speed_applied():
            summary = render_project_detailed(
                project,
                output_path,
                project._progress_with_persist(None),
                engine=engine_obj,
                resume=not no_resume,
                jobs=jobs_raw,
                force=force,
                output_format=fmt,
                output_profile=output_profile,
                normalize=normalize,
                validate_voices=False,
            )
    finally:
        project.chapters = orig_chapters

    project.output_path = Path(os.path.abspath(summary.output_path))
    project.progress.status = "complete"
    if project.project_path:
        with contextlib.suppress(OSError):
            project.save_render_progress()

    return {
        "dry_run": False,
        "output_path": _safe_display_path(summary.output_path, anchor),
        "format": fmt,
        "output_profile": output_profile,
        "rendered": summary.rendered,
        "skipped_cached": summary.skipped_cached,
        "failed": summary.failed,
        "total": summary.total,
        "is_complete": summary.is_complete,
        "is_retail_ready": summary.is_retail_ready,
        "chapters_embedded": summary.chapters_embedded,
        "mastering_applied": summary.mastering_applied,
        "degradations": summary.degradations,
        "missing_chapters": summary.missing_chapters,
        "failed_chapters": summary.failed_chapters,
        "acx_check": summary.acx_check,
        "total_duration_seconds": round(
            sum(ch.duration_seconds for ch in active_selected), 2
        ),
    }


_TOOL_DISPATCH: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "audiobooker_diagnose": _tool_diagnose,
    "audiobooker_voices": _tool_voices,
    "audiobooker_inspect_book": _tool_inspect_book,
    "audiobooker_suggest_casting": _tool_suggest_casting,
    "audiobooker_compile_project": _tool_compile_project,
    "audiobooker_project_status": _tool_project_status,
    "audiobooker_render": _tool_render,
}


def _format_tool_exception(exc: BaseException) -> dict[str, Any]:
    structured_fn = getattr(exc, "structured", None)
    if callable(structured_fn):
        try:
            payload = structured_fn()
            if isinstance(payload, dict) and payload.get("code"):
                payload.setdefault("hint", "")
                payload.setdefault("retryable", False)
                return payload
        except Exception:
            pass

    if isinstance(exc, FileNotFoundError):
        code = "FILE_NOT_FOUND"
    elif isinstance(exc, ImportError):
        code = "RENDER_BACKEND_UNAVAILABLE"
    elif isinstance(exc, ValueError):
        code = "INVALID_VALUE"
    else:
        code = "TOOL_EXECUTION_ERROR"

    return {
        "code": code,
        "message": str(exc),
        "hint": str(getattr(exc, "hint", "") or ""),
        "retryable": bool(getattr(exc, "retryable", False)),
    }


# ---------------------------------------------------------------------------
# JSON-RPC 2.0 Message Dispatch & Framing
# ---------------------------------------------------------------------------


def handle_jsonrpc_message(message: Any) -> Optional[dict[str, Any]]:
    """Process a single decoded JSON-RPC 2.0 message and return a response dict (or None for notifications)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        msg_id = message.get("id") if isinstance(message, dict) else None
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32600, "message": "Invalid Request: expected JSON-RPC 2.0 object."},
        }

    method = message.get("method")
    has_id = "id" in message
    msg_id = message.get("id")

    if not isinstance(method, str) or not method:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32600, "message": "Invalid Request: missing method string."},
        }

    # Notifications carry no 'id' member and MUST NOT emit a response frame.
    if not has_id or method.startswith("notifications/"):
        return None

    params = message.get("params")
    if params is None:
        params = {}
    elif not isinstance(params, dict):
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32602, "message": "Invalid params: expected JSON object."},
        }

    if method == "initialize":
        requested_ver = str(params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION)
        negotiated = (
            requested_ver
            if requested_ver in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "audiobooker",
                    "version": __version__,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}

    if method == "tools/call":
        tool_name = params.get("name")
        if not isinstance(tool_name, str) or tool_name not in _TOOL_DISPATCH:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {
                    "code": -32602,
                    "message": f"Unknown tool: {tool_name!r}. Available: {', '.join(_TOOL_DISPATCH)}.",
                },
            }
        tool_args = params.get("arguments")
        if tool_args is None:
            tool_args = {}
        elif not isinstance(tool_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {
                    "code": -32602,
                    "message": "Invalid params: 'arguments' must be a JSON object.",
                },
            }

        handler = _TOOL_DISPATCH[tool_name]
        # Guard stdout against stray prints from optional third-party libraries
        # so the stdio JSON-RPC pipe stays 100% uncorrupted.
        stdout_guard = io.StringIO()
        try:
            with contextlib.redirect_stdout(stdout_guard):
                payload = handler(tool_args)
            text_out = json.dumps(payload, indent=2, ensure_ascii=False)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": text_out}],
                    "structuredContent": payload,
                    "isError": False,
                },
            }
        except Exception as exc:
            err_payload = _format_tool_exception(exc)
            err_text = json.dumps(err_payload, indent=2, ensure_ascii=False)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": err_text}],
                    "structuredContent": err_payload,
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_framed_message(stream: BinaryIO) -> tuple[Optional[bytes], str]:
    """Read one inbound JSON-RPC frame (newline-delimited or Content-Length header).

    Returns (raw_json_bytes, framing_mode) where framing_mode is 'line' or 'header',
    or (None, 'eof') on EOF.
    """
    while True:
        first_line = stream.readline(MAX_MESSAGE_BYTES + 1)
        if not first_line:
            return None, "eof"
        if len(first_line) > MAX_MESSAGE_BYTES:
            raise ValueError(f"Inbound message exceeds {MAX_MESSAGE_BYTES} byte limit.")
        stripped = first_line.strip()
        if not stripped:
            continue

        if stripped.lower().startswith(b"content-length:"):
            parts = stripped.split(b":", 1)
            length = int(parts[1].strip())
            if length < 0 or length > MAX_MESSAGE_BYTES:
                raise ValueError(f"Invalid Content-Length: {length}")
            # Consume remaining headers up to blank line
            while True:
                hdr = stream.readline(4096)
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            if len(body) < length:
                return None, "eof"
            return body, "header"

        return stripped, "line"


def _write_framed_message(
    stream: BinaryIO, response: dict[str, Any], framing_mode: str
) -> None:
    encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
    if framing_mode == "header":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header)
        stream.write(encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def run_stdio_server(
    stdin: Optional[BinaryIO] = None,
    stdout: Optional[BinaryIO] = None,
) -> int:
    """Run the synchronous MCP JSON-RPC 2.0 server loop over stdio."""
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer

    while True:
        try:
            raw_bytes, framing = _read_framed_message(in_stream)
        except ValueError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            _write_framed_message(out_stream, err_resp, "line")
            continue

        if raw_bytes is None:
            return 0

        try:
            decoded = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            _write_framed_message(out_stream, err_resp, framing)
            continue

        if isinstance(decoded, list):
            if not decoded:
                _write_framed_message(
                    out_stream,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "Invalid Request: empty batch."},
                    },
                    framing,
                )
                continue
            responses = [
                resp
                for item in decoded
                if (resp := handle_jsonrpc_message(item)) is not None
            ]
            if responses:
                encoded = json.dumps(responses, ensure_ascii=False).encode("utf-8")
                if framing == "header":
                    out_stream.write(
                        f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii") + encoded
                    )
                else:
                    out_stream.write(encoded + b"\n")
                out_stream.flush()
            continue

        response = handle_jsonrpc_message(decoded)
        if response is not None:
            _write_framed_message(out_stream, response, framing)
