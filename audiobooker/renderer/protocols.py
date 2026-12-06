"""
Renderer protocols — lightweight interfaces for TTS and FFmpeg.

These allow the render pipeline to be tested without real
voice-soundboard or FFmpeg installed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional, Protocol, runtime_checkable

if TYPE_CHECKING:
    from audiobooker.renderer.output import AssemblyResult


@dataclass
class SynthesisResult:
    """Result of synthesizing a chapter to audio."""
    audio_path: Path
    duration_seconds: float
    warnings: list[str] = field(default_factory=list)


@runtime_checkable
class TTSEngine(Protocol):
    """Interface for text-to-speech synthesis."""

    def synthesize(
        self,
        script: str,
        voices: dict[str, str],
        output_path: Path,
        progress_callback: Optional[Callable] = None,
    ) -> SynthesisResult: ...

    # F-RENDER-B-012: Optional capabilities discovery
    def capabilities(self) -> dict[str, bool]:
        """Return engine capabilities (optional — defaults provided).

        Known keys:
            streaming: Whether the engine supports streaming synthesis.
            emotions: Whether the engine supports emotion tags.
            ssml: Whether the engine supports SSML input.
            multi_speaker: Whether the engine supports multiple speakers.
            thread_safe: Whether ``synthesize()`` may be entered by more than
                one thread at a time on the SAME instance. Defaults to False —
                see the thread-safety contract below.

        Thread-safety contract (RH-B-003)
        ---------------------------------
        ``audiobooker render --jobs N`` renders N chapters at once from a
        thread pool. It used to call ``synthesize()`` on ONE shared engine
        instance from all N workers with nothing written down about whether
        that was allowed. Almost every real TTS backend is stateful — a
        loaded torch/ONNX model, a session object, a single HTTP connection,
        a global voice register — so a third-party engine registered through
        the ``audiobooker.tts_engines`` entry point was entered concurrently
        by construction. The failure mode is not a clean exception; it is
        interleaved or cross-voiced audio in some chapters, which passes the
        size and duration checks and is only found on listen-back.

        So: ``thread_safe`` defaults to **False**, and the renderer serializes
        ``synthesize()`` behind a lock for any engine that does not explicitly
        advertise ``{"thread_safe": True}``. An engine opts in only when
        concurrent ``synthesize()`` calls on one instance are genuinely safe
        (re-entrant model state, per-call sessions, its own internal locking).
        Engines that do not implement ``capabilities()`` at all are treated as
        NOT thread-safe.
        """
        return {
            "streaming": False,
            "emotions": False,
            "ssml": False,
            "multi_speaker": False,
            # RH-B-003: opt-in, never assumed. See the contract above.
            "thread_safe": False,
        }

    # FT-ENGINE-001: list_voices() is a genuinely OPTIONAL discovery hook — see
    # the module-level attachment below. It is deliberately NOT declared in the
    # Protocol body: PEP 544 has no notion of an optional member, so a method in
    # the class body (even one with a default body) is REQUIRED of every
    # implementer. Declaring it here wrongly rejected the built-in
    # _VoiceSoundboardEngine and the _SerializedEngine wrapper, neither of which
    # implements list_voices (the built-in deliberately does not — it falls back
    # to voice_soundboard.config.VOICES; see voice_registry). Callers MUST probe
    # with hasattr()/getattr() (or casting.voice_registry._ListsVoices), never
    # isinstance against TTSEngine.


def _tts_engine_default_list_voices(self) -> list[str]:  # pragma: no cover - optional hook
    """Return the voice IDs this engine supports (optional).

    Engines MAY implement ``list_voices()`` to advertise their own catalog;
    those that do not simply omit it and callers fall back to the
    voice-soundboard catalog. Attached to :class:`TTSEngine` below purely so
    ``hasattr(TTSEngine, "list_voices")`` holds and opt-in engines have a
    documented signature to match — it is NOT a conformance requirement.
    """
    return []


# Expose the optional hook on the Protocol class for discovery/documentation
# without making it a structural conformance requirement (see the note above).
TTSEngine.list_voices = _tts_engine_default_list_voices  # type: ignore[attr-defined]


@dataclass
class RunResult:
    """Result of running an external command."""
    returncode: int
    stdout: str = ""
    stderr: str = ""

    def __post_init__(self) -> None:
        """Enforce the declared ``str`` contract on both streams.

        Every consumer of this type calls ``.strip()`` on stdout/stderr. A
        runner that hands back None (subprocess does exactly that when a
        text-mode decode fails in its reader thread) would break all of them
        identically, so normalize at the boundary instead.
        """
        if self.stdout is None:
            self.stdout = ""
        if self.stderr is None:
            self.stderr = ""


@runtime_checkable
class FFmpegRunner(Protocol):
    """Interface for running FFmpeg commands."""

    def run(self, args: list[str]) -> RunResult: ...


# F-RENDER-B-016: Formal AssemblerProtocol
@runtime_checkable
class AssemblerProtocol(Protocol):
    """Interface for audio assembly (chapter WAVs -> final audiobook)."""

    def __call__(
        self,
        chapter_files: list[tuple[Path, str, float]],
        output_path: Path,
        title: str = "Audiobook",
        author: str = "",
        chapter_pause_ms: int = 2000,
    ) -> "AssemblyResult": ...
