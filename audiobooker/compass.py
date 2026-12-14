"""Tool Compass (v2.6.1+) progressive semantic MCP gateway & client snippet builders
for Audiobooker.

Produces BOM-free UTF-8 `compass_config.json` documents matching
`CompassConfig.from_dict()` in `tool-compass >= 2.6.1` and MCP client snippets
for Claude Code, Antigravity, Cursor, and VS Code.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

COMPASS_MODES: tuple[str, ...] = (
    "creative-worlds",
    "jam-studio",
    "solo",
    "full-studio",
)

COMPASS_EMBEDDERS: tuple[str, ...] = (
    "ollama",
    "npu",
    "openai-compatible",
    "hash",
)

COMPASS_CLIENTS: tuple[str, ...] = (
    "claude",
    "antigravity",
    "cursor",
    "vscode",
)

COMPASS_RUNNERS: tuple[str, ...] = ("npx", "uvx", "python", "docker")

STUDIO_SERVER_IDS: tuple[str, ...] = (
    "audiobooker",
    "voice",
    "jam",
    "humor",
    "storyboard",
    "world",
    "intern",
    "knowledge",
    "polyglot",
)

SOUNDBOARD_BACKEND_CHOICES: tuple[str, ...] = (
    "kokoro",
    "piper",
    "openai",
    "coqui",
    "mock",
    "auto",
)

COMPASS_PRESET_SERVERS: dict[str, tuple[str, ...]] = {
    "creative-worlds": (
        "audiobooker",
        "voice",
        "storyboard",
        "world",
        "humor",
        "intern",
    ),
    "jam-studio": (
        "audiobooker",
        "voice",
        "jam",
        "humor",
    ),
    "solo": ("audiobooker",),
    "full-studio": (
        "audiobooker",
        "voice",
        "jam",
        "humor",
        "storyboard",
        "world",
        "intern",
        "knowledge",
        "polyglot",
    ),
}

AUDIOBOOKER_COMPASS_KEYWORDS: tuple[str, ...] = (
    "audiobook",
    "audiobooker",
    "epub",
    "pdf",
    "docx",
    "m4b",
    "mp3",
    "narration",
    "narrate",
    "multi-voice",
    "casting",
    "dialogue",
    "chapters",
    "acx",
    "lufs",
    "kokoro",
    "tts",
)


class CompassOptionError(ValueError):
    """Raised when invalid Tool Compass builder or CLI arguments are supplied."""


def _build_studio_backend_catalog(
    *,
    local: bool = False,
    tts_url: str | None = None,
    soundboard_backend: str | None = None,
) -> dict[str, dict[str, Any]]:
    audiobooker_command = sys.executable if local else "uvx"
    audiobooker_args = (
        ["-m", "audiobooker.cli", "mcp"]
        if local
        else ["--from", "audiobooker-ai", "audiobooker", "mcp"]
    )

    audiobooker_env: dict[str, str] = {}
    voice_env: dict[str, str] = {}
    if tts_url and tts_url.strip():
        clean_url = tts_url.strip()
        audiobooker_env["VOICE_SOUNDBOARD_TTS_URL"] = clean_url
        voice_env["VOICE_SOUNDBOARD_TTS_URL"] = clean_url
    if soundboard_backend and soundboard_backend.strip():
        audiobooker_env["AUDIOBOOKER_SOUNDBOARD_BACKEND"] = soundboard_backend.strip()

    return {
        "audiobooker": {
            "type": "stdio",
            "command": audiobooker_command,
            "args": audiobooker_args,
            "env": audiobooker_env,
            "default_timeout": 120.0,
            "category": "voice",
            "description": (
                "Audiobooker (7 tools, 52+ Kokoro voices across 8 languages): "
                "convert EPUB, TXT, Markdown, PDF, and DOCX books into multi-voice "
                "narrated audiobooks (M4B, MP3, Opus, FLAC, WAV) with dialogue detection, "
                "speaker attribution, character voice casting, chapter markers, and ACX retail mastering."
            ),
            "keywords": list(AUDIOBOOKER_COMPASS_KEYWORDS),
        },
        "voice": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@mcptoolshop/voice-soundboard-mcp"],
            "env": voice_env,
            "default_timeout": 30.0,
            "category": "voice",
            "description": (
                "Voice Soundboard (5 tools, 52 Kokoro/Piper voices across 9 languages, "
                "5 presets, 13 emotions, 6 humor moods): low-latency text-to-speech "
                "synthesis, multi-speaker dialogue table-reads, ComedicVoiceDirective v2 "
                "prosody, SSML-lite, procedural SFX tags, and -18 LUFS stem mastering."
            ),
            "keywords": [
                "voice",
                "tts",
                "speech",
                "speak",
                "soundboard",
                "dialogue",
                "prosody",
                "ssml",
                "kokoro",
                "piper",
                "lufs",
                "mastering",
                "sfx",
                "table-read",
            ],
        },
        "jam": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "-p", "@mcptoolshop/ai-jam-sessions", "ai-jam-sessions-mcp"],
            "env": {},
            "default_timeout": 60.0,
            "category": "music",
            "description": (
                "AI Jam Sessions (56 tools across Learn, Play, Practice, Sing, Guitar, "
                "Build, Score, and Listen): piano, guitar & vocal synthesis, 109 annotated "
                "MIDI songs, SVG piano rolls, interactive HTML guitar tablature, CQT PNG "
                "spectrograms, and BS.1770-4 LUFS audio QA."
            ),
            "keywords": [
                "music",
                "piano",
                "guitar",
                "midi",
                "singing",
                "soundtrack",
                "spectrogram",
                "lufs",
                "ensemble",
            ],
        },
        "humor": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@mcptoolshop/sensor-humor"],
            "env": {},
            "default_timeout": 30.0,
            "category": "creative",
            "description": (
                "Sensor Humor: character-first comedic commentary, writers-room sidekick "
                "reactions, playful critiques, mood direction, and ComedicVoiceDirective v2 "
                "prosody cues."
            ),
            "keywords": [
                "humor",
                "comedy",
                "joke",
                "roast",
                "sidekick",
                "improv",
                "banter",
                "character",
                "mood",
            ],
        },
        "storyboard": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@storyboard-os/mcp"],
            "env": {},
            "default_timeout": 30.0,
            "category": "creative",
            "description": (
                "Storyboard OS (9 C3-safe tools across RPG, Marketing, Cinematic, and "
                "Screenplay verticals): inspect, validate, signals, structural diff, 12 Gold "
                "templates, C4 Handoff export, Post-C4 compilers, and contrastive patch proposals."
            ),
            "keywords": [
                "storyboard",
                "narrative",
                "quest",
                "screenplay",
                "cinematic",
                "marketing",
                "fountain",
                "fdx",
                "handoff",
                "patch",
            ],
        },
        "world": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@world-forge/mcp"],
            "env": {},
            "default_timeout": 30.0,
            "category": "creative",
            "description": (
                "World Forge (7 pure in-memory tools): 2D/2.5D RPG world scaffolding, "
                "89-rule schema validation, export readiness inspection, Unreal pack "
                "migration/diffing, and deterministic AI RPG Engine, Godot 4, and UE5 compilation."
            ),
            "keywords": [
                "world",
                "world-forge",
                "worldbuilding",
                "rpg",
                "dungeon",
                "godot",
                "unreal",
                "ai-rpg-engine",
                "map",
                "spawn",
            ],
        },
        "intern": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "ollama-intern-mcp"],
            "env": {},
            "default_timeout": 120.0,
            "category": "analysis",
            "description": (
                "Ollama Intern (44 job-shaped local-LLM tools): log triage, "
                "incident/change/repo briefs & durable packs, hybrid corpus RAG, code "
                "review & citations, multi-file refactor plans, and claim verification."
            ),
            "keywords": [
                "ollama",
                "intern",
                "local-llm",
                "summarize",
                "batch",
                "analyze",
                "delegate",
                "brief",
                "rag",
            ],
        },
        "knowledge": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "-p", "@mcptoolshop/repo-knowledge", "rk", "mcp"],
            "env": {},
            "default_timeout": 30.0,
            "category": "search",
            "description": (
                "Repo Knowledge (30 tools): SQLite + FTS5 relational repository knowledge "
                "base, thesis & architecture notes, 80-control security/quality audit "
                "evidence, and dogfood intelligence."
            ),
            "keywords": [
                "repo",
                "knowledge",
                "fts5",
                "audit",
                "architecture",
                "posture",
                "findings",
                "dogfood",
                "inventory",
            ],
        },
        "polyglot": {
            "type": "stdio",
            "command": "npx",
            "args": ["-y", "@mcptoolshop/polyglot-mcp"],
            "env": {},
            "default_timeout": 180.0,
            "category": "translation",
            "description": (
                "Polyglot MCP: local TranslateGemma multi-language README and Markdown "
                "translation with segment-level caching and span pinning."
            ),
            "keywords": [
                "translate",
                "translation",
                "readme",
                "i18n",
                "polyglot",
                "languages",
                "markdown",
                "translategemma",
            ],
        },
    }


def build_compass_config(
    *,
    mode: str = "creative-worlds",
    servers: list[str] | tuple[str, ...] | None = None,
    embedder: str = "ollama",
    embed_url: str | None = None,
    embed_model: str | None = None,
    inline_schemas_top_n: int = 2,
    local: bool = False,
    tts_url: str | None = None,
    soundboard_backend: str | None = None,
) -> dict[str, Any]:
    """Build a `tool-compass` v2.6.1+ gateway configuration dict matching `CompassConfig.from_dict()`."""
    if mode not in COMPASS_MODES:
        raise CompassOptionError(
            f'Unknown compass --mode "{mode}". Available: {", ".join(COMPASS_MODES)}.'
        )
    if embedder not in COMPASS_EMBEDDERS:
        raise CompassOptionError(
            f'Unknown compass --embedder "{embedder}". Available: {", ".join(COMPASS_EMBEDDERS)}.'
        )
    if (
        soundboard_backend is not None
        and soundboard_backend not in SOUNDBOARD_BACKEND_CHOICES
    ):
        raise CompassOptionError(
            f'Unknown --soundboard-backend "{soundboard_backend}". '
            f'Available: {", ".join(SOUNDBOARD_BACKEND_CHOICES)}.'
        )
    if (
        isinstance(inline_schemas_top_n, bool)
        or not isinstance(inline_schemas_top_n, int)
        or inline_schemas_top_n < 0
        or inline_schemas_top_n > 10
    ):
        raise CompassOptionError(
            f'Invalid --inline-schemas "{inline_schemas_top_n}". Must be an integer between 0 and 10.'
        )

    if servers is not None:
        cleaned = [s.strip() for s in servers if s and s.strip()]
        if not cleaned:
            raise CompassOptionError(
                f'--servers must include at least one server ({", ".join(STUDIO_SERVER_IDS)}).'
            )
        selected_ids: list[str] = []
        for raw in cleaned:
            if raw not in STUDIO_SERVER_IDS:
                raise CompassOptionError(
                    f'Unknown studio server "{raw}" in --servers. Available: {", ".join(STUDIO_SERVER_IDS)}.'
                )
            if raw not in selected_ids:
                selected_ids.append(raw)
    else:
        selected_ids = list(COMPASS_PRESET_SERVERS[mode])

    catalog = _build_studio_backend_catalog(
        local=local,
        tts_url=tts_url,
        soundboard_backend=soundboard_backend,
    )
    backends = {server_id: catalog[server_id] for server_id in selected_ids}

    base: dict[str, Any] = {
        "default_top_k": 6,
        "min_confidence": 0.25,
        "hybrid_search": True,
        "progressive_disclosure": True,
        "compass_inline_schemas_top_n": inline_schemas_top_n,
        "auto_sync": True,
        "backends": backends,
    }

    if embedder == "ollama":
        return {
            "embedding_provider": "ollama",
            "ollama_url": embed_url or "http://localhost:11434",
            "embedding_model": embed_model or "nomic-embed-text",
            **base,
        }
    if embedder == "npu":
        return {
            "embedding_provider": "ollama",
            "ollama_url": embed_url or "http://127.0.0.1:11491",
            "embedding_model": embed_model or "bge-base-en-v1.5",
            "embedding_query_prefix": "",
            "embedding_document_prefix": "",
            **base,
        }
    if embedder == "openai-compatible":
        return {
            "embedding_provider": "openai-compatible",
            "embedding_base_url": embed_url or "http://127.0.0.1:1234",
            "embedding_model": embed_model or "text-embedding-3-small",
            **base,
        }
    return {
        "embedding_provider": "hash",
        **base,
    }


def build_compass_client_config(
    *,
    client: str = "claude",
    runner: str = "npx",
    config_path: str = "./compass_config.json",
    server_name: str = "tool-compass",
) -> dict[str, Any]:
    """Build an MCP client config snippet pointing at `tool-compass serve`."""
    if client not in COMPASS_CLIENTS:
        raise CompassOptionError(
            f'Unknown --client "{client}". Available: {", ".join(COMPASS_CLIENTS)}.'
        )
    if runner not in COMPASS_RUNNERS:
        raise CompassOptionError(
            f'Unknown --runner "{runner}". Available: {", ".join(COMPASS_RUNNERS)}.'
        )

    if runner == "npx":
        entry: dict[str, Any] = {
            "command": "npx",
            "args": ["-y", "@mcptoolshop/tool-compass", "serve"],
            "env": {"TOOL_COMPASS_CONFIG": config_path},
        }
    elif runner == "uvx":
        entry = {
            "command": "uvx",
            "args": ["tool-compass", "serve"],
            "env": {"TOOL_COMPASS_CONFIG": config_path},
        }
    elif runner == "python":
        entry = {
            "command": "tool-compass",
            "args": ["serve"],
            "env": {"TOOL_COMPASS_CONFIG": config_path},
        }
    else:
        entry = {
            "command": "docker",
            "args": [
                "run",
                "--rm",
                "-i",
                "-v",
                f"{config_path}:/app/compass_config.json:ro",
                "-e",
                "TOOL_COMPASS_CONFIG=/app/compass_config.json",
                "ghcr.io/mcp-tool-shop-org/tool-compass:gateway",
            ],
        }

    servers_block = {server_name: entry}
    if client == "vscode":
        return {"mcp": {"servers": servers_block}}
    return {"mcpServers": servers_block}


def write_compass_config_file(out_path: str | Path, config: dict[str, Any]) -> str:
    """Atomically write BOM-free UTF-8 `compass_config.json` and return resolved path."""
    resolved = Path(out_path).resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = resolved.parent / f"{resolved.name}.{os.getpid()}.tmp"
    tmp_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp_path, resolved)
    return str(resolved)
