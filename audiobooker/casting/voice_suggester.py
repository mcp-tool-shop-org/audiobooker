"""
Voice suggestion engine for Audiobooker.

Provides ranked voice suggestions per speaker based on:
1. Voice registry metadata/tags (if available from voice-soundboard)
2. Curated heuristics (narrator vs dialogue, gender cues, diversity)
3. Name-based gender inference (FT-CAST-005)
4. Age/archetype detection for style matching (FT-CAST-006)
5. Dynamic voice metadata from voice-soundboard (FT-CAST-016)

Suggestions are explainable: each comes with a human-readable reason.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional, Protocol, TypedDict, runtime_checkable

from audiobooker.language.profile import LanguageProfile, get_profile
from audiobooker.models import CastingTable

if TYPE_CHECKING:
    from audiobooker.project import AudiobookProject

logger = logging.getLogger("audiobooker.casting.suggester")


# ---------------------------------------------------------------------------
# FT-CAST-005: Name-based gender inference — curated top 50 per gender
# ---------------------------------------------------------------------------

_FEMALE_NAMES: frozenset[str] = frozenset({
    "mary", "patricia", "jennifer", "linda", "barbara", "elizabeth",
    "susan", "jessica", "sarah", "karen", "lisa", "nancy", "betty",
    "margaret", "sandra", "ashley", "dorothy", "kimberly", "emily",
    "donna", "michelle", "carol", "amanda", "melissa", "deborah",
    "stephanie", "rebecca", "sharon", "laura", "cynthia", "kathleen",
    "amy", "angela", "shirley", "anna", "brenda", "pamela", "emma",
    "nicole", "helen", "samantha", "katherine", "christine", "alice",
    "rachel", "carolyn", "janet", "catherine", "maria", "heather",
})

_MALE_NAMES: frozenset[str] = frozenset({
    "james", "robert", "john", "michael", "david", "william", "richard",
    "joseph", "thomas", "charles", "christopher", "daniel", "matthew",
    "anthony", "mark", "donald", "steven", "paul", "andrew", "joshua",
    "kenneth", "kevin", "brian", "george", "timothy", "ronald", "edward",
    "jason", "jeffrey", "ryan", "jacob", "gary", "nicholas", "eric",
    "jonathan", "stephen", "larry", "justin", "scott", "brandon",
    "benjamin", "samuel", "raymond", "gregory", "frank", "alexander",
    "patrick", "jack", "henry", "peter",
})


# ---------------------------------------------------------------------------
# FT-CAST-006: Age and archetype keyword maps
# ---------------------------------------------------------------------------

_AGE_KEYWORDS: dict[str, str] = {
    "child": "young",
    "boy": "young",
    "girl": "young",
    "kid": "young",
    "young": "young",
    "old": "old",
    "elderly": "old",
    "ancient": "old",
    "aged": "old",
    "grandfather": "old",
    "grandmother": "old",
    "grandpa": "old",
    "grandma": "old",
}

_ARCHETYPE_KEYWORDS: dict[str, str] = {
    "captain": "commanding",
    "king": "commanding",
    "queen": "commanding",
    "general": "commanding",
    "commander": "commanding",
    "servant": "calm",
    "maid": "calm",
    "butler": "calm",
    "witch": "expressive",
    "wizard": "expressive",
    "sorcerer": "expressive",
    "doctor": "neutral",
    "priest": "calm",
    "monk": "calm",
    "soldier": "powerful",
    "warrior": "powerful",
    "knight": "powerful",
    "guard": "powerful",
}

class _StylePreference(TypedDict):
    """A style preference's tag-overlap bonus set and its style label."""

    tags_bonus: set[str]
    style: str


# Map age/archetype style preferences to voice style bonuses
_STYLE_PREFERENCE: dict[str, _StylePreference] = {
    "young": {"tags_bonus": {"young", "energetic"}, "style": "expressive"},
    "old": {"tags_bonus": {"deep", "authoritative"}, "style": "calm"},
    "commanding": {"tags_bonus": {"commanding", "authoritative", "deep"}, "style": "powerful"},
    "calm": {"tags_bonus": {"gentle", "warm"}, "style": "calm"},
    "expressive": {"tags_bonus": {"expressive", "elegant"}, "style": "expressive"},
    "neutral": {"tags_bonus": {"clear", "neutral"}, "style": "neutral"},
    "powerful": {"tags_bonus": {"commanding", "deep", "powerful"}, "style": "powerful"},
}


# ---------------------------------------------------------------------------
# Suggestion output
# ---------------------------------------------------------------------------

@dataclass
class VoiceSuggestion:
    """A single voice suggestion with reason."""
    voice_id: str
    score: float            # 0.0 - 1.0 (normalized)
    reason: str             # Human-readable explanation
    tags: list[str] = field(default_factory=list)
    low_confidence: bool = False  # True when the pick has no real matching signal


# Reasons that carry no speaker-specific matching signal — a pick whose ONLY
# reasons are these is a baseline guess, not a real match.
_BASELINE_REASONS: frozenset[str] = frozenset({
    "default suggestion",
    "curated voice",
})


@dataclass
class SpeakerSuggestions:
    """Suggestions for a single speaker."""
    speaker: str
    suggestions: list[VoiceSuggestion] = field(default_factory=list)

    @property
    def top(self) -> Optional[VoiceSuggestion]:
        return self.suggestions[0] if self.suggestions else None


# ---------------------------------------------------------------------------
# Voice metadata (from voice-soundboard or fallback)
# ---------------------------------------------------------------------------

@dataclass
class VoiceInfo:
    """Metadata about a voice."""
    voice_id: str
    gender: str = "unknown"   # "male" | "female" | "neutral" | "unknown"
    accent: str = "american"  # "american" | "british" | "japanese" | ... | "unknown"
    style: str = "neutral"    # "neutral" | "expressive" | "powerful" | "calm"
    tags: list[str] = field(default_factory=list)
    name: str = ""
    language: str = ""


# Known voice metadata (from voice-soundboard Kokoro naming convention across 8 locales)
# Convention: {locale}{gender}_ where gender is f=female, m=male
_VOICE_PREFIX_MAP = {
    "af_": ("female", "american"),
    "am_": ("male", "american"),
    "bf_": ("female", "british"),
    "bm_": ("male", "british"),
    "jf_": ("female", "japanese"),
    "jm_": ("male", "japanese"),
    "zf_": ("female", "chinese"),
    "zm_": ("male", "chinese"),
    "ef_": ("female", "spanish"),
    "em_": ("male", "spanish"),
    "ff_": ("female", "french"),
    "fm_": ("male", "french"),
    "hf_": ("female", "hindi"),
    "hm_": ("male", "hindi"),
    "if_": ("female", "italian"),
    "im_": ("male", "italian"),
    "pf_": ("female", "portuguese"),
    "pm_": ("male", "portuguese"),
}

_PREFIX_LANGUAGE_MAP = {
    "af_": "en",
    "am_": "en",
    "bf_": "en-gb",
    "bm_": "en-gb",
    "jf_": "ja",
    "jm_": "ja",
    "zf_": "zh",
    "zm_": "zh",
    "ef_": "es",
    "em_": "es",
    "ff_": "fr",
    "fm_": "fr",
    "hf_": "hi",
    "hm_": "hi",
    "if_": "it",
    "im_": "it",
    "pf_": "pt-br",
    "pm_": "pt-br",
}

# Map voice-soundboard v2.5.10 VoiceInfo.style descriptors into Audiobooker's
# 4 scoring style buckets + rich trait tags.
_SOUNDBOARD_STYLE_MAP: dict[str, tuple[str, list[str]]] = {
    "authoritative": ("calm", ["narrator", "authoritative"]),
    "storytelling": ("calm", ["narrator", "warm"]),
    "calm": ("calm", ["narrator", "gentle"]),
    "caring": ("calm", ["narrator", "warm"]),
    "smooth": ("calm", ["narrator", "deep"]),
    "gentle": ("calm", ["gentle", "warm"]),
    "soft": ("calm", ["gentle"]),
    "warm": ("expressive", ["warm"]),
    "musical": ("expressive", ["narrator", "elegant"]),
    "refined": ("expressive", ["elegant", "warm"]),
    "sophisticated": ("calm", ["narrator", "elegant"]),
    "youthful": ("expressive", ["dialogue", "young", "energetic"]),
    "playful": ("expressive", ["dialogue", "young", "energetic"]),
    "bright": ("expressive", ["dialogue", "energetic"]),
    "airy": ("expressive", ["young", "energetic"]),
    "jolly": ("expressive", ["dialogue", "warm"]),
    "powerful": ("powerful", ["narrator", "powerful", "commanding", "deep"]),
    "deep": ("powerful", ["narrator", "deep", "authoritative"]),
    "resonant": ("powerful", ["deep", "commanding"]),
    "confident": ("neutral", ["dialogue", "clear", "commanding"]),
    "professional": ("neutral", ["dialogue", "clear"]),
    "balanced": ("neutral", ["clear", "neutral"]),
    "clear": ("neutral", ["dialogue", "clear"]),
    "friendly": ("neutral", ["dialogue", "warm"]),
    "proper": ("neutral", ["dialogue", "refined"]),
    "neutral": ("neutral", ["clear", "neutral"]),
}

# Curated voice notes (personality traits for better matching)
_VOICE_NOTES: dict[str, dict] = {
    "af_heart": {"style": "calm", "tags": ["narrator", "warm", "default"]},
    "af_aoede": {"style": "expressive", "tags": ["narrator", "elegant"]},
    "af_jessica": {"style": "neutral", "tags": ["dialogue", "clear"]},
    "af_sky": {"style": "expressive", "tags": ["young", "energetic"]},
    "am_eric": {"style": "neutral", "tags": ["dialogue", "clear"]},
    "am_fenrir": {"style": "powerful", "tags": ["narrator", "deep", "commanding"]},
    "am_liam": {"style": "neutral", "tags": ["dialogue", "young"]},
    "am_onyx": {"style": "calm", "tags": ["narrator", "deep"]},
    "bf_alice": {"style": "neutral", "tags": ["dialogue", "refined"]},
    "bf_emma": {"style": "expressive", "tags": ["dialogue", "warm"]},
    "bf_isabella": {"style": "calm", "tags": ["narrator", "gentle"]},
    "bm_george": {"style": "calm", "tags": ["narrator", "authoritative"]},
    "bm_lewis": {"style": "neutral", "tags": ["dialogue", "clear"]},
}


# FT-CAST-016: Runtime voice metadata cache (populated from voice-soundboard)
_RUNTIME_VOICE_METADATA: dict[str, dict] = {}
_RUNTIME_METADATA_LOADED: bool = False


def _map_soundboard_voice_entry(vid: str, vdata: object) -> dict:
    """Convert a voice_soundboard VOICES entry (VoiceInfo dataclass or legacy dict) to metadata."""
    if isinstance(vdata, dict):
        return {
            "id": str(vdata.get("id", vid)),
            "name": str(vdata.get("name", "")),
            "style": vdata.get("style", "neutral"),
            "tags": list(vdata.get("tags", [])),
            "gender": vdata.get("gender"),
            "accent": vdata.get("accent"),
            "language": str(vdata.get("language", "")),
        }

    # voice_soundboard.compiler.voices.VoiceInfo dataclass (id, name, gender, accent, style, language)
    has_voice_attrs = any(
        hasattr(vdata, attr) for attr in ("gender", "accent", "style", "language")
    )
    if not has_voice_attrs:
        return {}

    raw_style = str(getattr(vdata, "style", "neutral") or "neutral").lower()
    mapped_style, derived_tags = _SOUNDBOARD_STYLE_MAP.get(
        raw_style, ("neutral", [raw_style] if raw_style else [])
    )
    curated = _VOICE_NOTES.get(vid)
    if curated:
        # Preserve curated style and tags for the 13 anchor voices while adding
        # non-conflicting traits so narrator/low-confidence contracts stay exact.
        final_style = curated.get("style", mapped_style)
        final_tags = list(curated.get("tags", []))
    else:
        final_style = mapped_style
        final_tags = list(derived_tags)
        if raw_style and raw_style not in final_tags:
            final_tags.append(raw_style)

    return {
        "id": str(getattr(vdata, "id", vid) or vid),
        "name": str(getattr(vdata, "name", "") or ""),
        "gender": getattr(vdata, "gender", None),
        "accent": getattr(vdata, "accent", None),
        "style": final_style,
        "raw_style": raw_style,
        "language": str(getattr(vdata, "language", "") or ""),
        "tags": final_tags,
    }


def _load_runtime_voice_metadata() -> None:
    """FT-CAST-016: Try to load voice metadata from voice-soundboard at runtime."""
    global _RUNTIME_VOICE_METADATA, _RUNTIME_METADATA_LOADED
    if _RUNTIME_METADATA_LOADED:
        return
    _RUNTIME_METADATA_LOADED = True
    try:
        from audiobooker.casting.voice_registry import load_soundboard_voices

        voices_map = load_soundboard_voices()
        for vid, vdata in voices_map.items():
            vid_str = str(vid)
            _RUNTIME_VOICE_METADATA[vid_str] = _map_soundboard_voice_entry(
                vid_str, vdata
            )
        logger.info(
            "FT-CAST-016: Loaded runtime voice metadata for %d voices from voice-soundboard",
            len(_RUNTIME_VOICE_METADATA),
        )
    except (ImportError, AttributeError):
        logger.debug(
            "FT-CAST-016: voice-soundboard not available — using fallback _VOICE_NOTES"
        )


# Alias matching voice-notes terminology
_load_runtime_voice_notes = _load_runtime_voice_metadata


def _get_voice_info(voice_id: str) -> VoiceInfo:
    """Build VoiceInfo from voice ID conventions, runtime metadata, and curated notes."""
    # FT-CAST-016: Try runtime metadata first
    _load_runtime_voice_metadata()

    gender = "unknown"
    accent = "unknown"
    language = ""
    name = ""
    matched_prefix = False
    for prefix, (g, a) in _VOICE_PREFIX_MAP.items():
        if voice_id.startswith(prefix):
            gender = g
            accent = a
            language = _PREFIX_LANGUAGE_MAP.get(prefix, "")
            matched_prefix = True
            break

    if not matched_prefix:
        logger.debug(
            "Voice %r has unknown prefix — gender/accent will be 'unknown'", voice_id,
        )

    # FT-CAST-016: Prefer runtime metadata, fall back to curated notes
    runtime = _RUNTIME_VOICE_METADATA.get(voice_id)
    if runtime:
        style = runtime.get("style", "neutral")
        tags = list(runtime.get("tags", []))
        if runtime.get("gender"):
            gender = str(runtime["gender"])
        if runtime.get("accent"):
            accent = str(runtime["accent"])
        if runtime.get("language"):
            language = str(runtime["language"])
        if runtime.get("name"):
            name = str(runtime["name"])
        logger.debug("Voice %r: using runtime metadata", voice_id)
    else:
        notes = _VOICE_NOTES.get(voice_id, {})
        style = notes.get("style", "neutral")
        tags = list(notes.get("tags", []))
        logger.debug("Voice %r: using fallback curated notes", voice_id)

    return VoiceInfo(
        voice_id=voice_id,
        gender=gender,
        accent=accent,
        style=style,
        tags=tags,
        name=name,
        language=language,
    )


# ---------------------------------------------------------------------------
# Voice registry protocol (for testing)
# ---------------------------------------------------------------------------

@runtime_checkable
class VoiceRegistry(Protocol):
    """Interface for querying available voices."""
    def list_voices(self) -> list[str]: ...


class DefaultVoiceRegistry:
    """Queries real voice-soundboard."""

    def list_voices(self) -> list[str]:
        from audiobooker.casting.voice_registry import (
            VoiceBackendIncompatibleError,
            VoiceBackendUnavailableError,
            get_available_voices,
        )

        try:
            return sorted(get_available_voices())
        except VoiceBackendIncompatibleError as exc:
            # Drift, not absence. The curated table is a frozen snapshot; if we
            # fall back silently, downstream suggestions recommend voice IDs the
            # real backend may no longer have. Say so at WARNING, naming the
            # module that actually failed.
            logger.warning(
                "voice-soundboard is installed but module %r could not be "
                "imported (%s) — falling back to a FROZEN curated list of %d "
                "voices. Suggestions may name voices the installed backend does "
                "not have.",
                exc.module, exc, len(_VOICE_NOTES),
            )
            return sorted(_VOICE_NOTES.keys())
        except VoiceBackendUnavailableError:
            logger.info(
                "voice-soundboard not available — falling back to curated voice list (%d voices)",
                len(_VOICE_NOTES),
            )
            return sorted(_VOICE_NOTES.keys())
        except ImportError as exc:  # pragma: no cover - defensive
            logger.warning(
                "voice-soundboard could not be queried (%s) — falling back to "
                "curated voice list (%d voices)", exc, len(_VOICE_NOTES),
            )
            return sorted(_VOICE_NOTES.keys())


# ---------------------------------------------------------------------------
# Suggester
# ---------------------------------------------------------------------------

def _build_gender_cue_pattern(words: frozenset[str]) -> re.Pattern:
    """Build a compiled regex from a set of gender cue words."""
    if not words:
        return re.compile(r"(?!)")  # never matches
    alt = "|".join(re.escape(w) for w in sorted(words))
    return re.compile(rf"\b(?:{alt})\b", re.IGNORECASE)


class VoiceSuggester:
    """
    Suggests voices for speakers based on heuristics and metadata.

    Args:
        registry: Voice registry to query (defaults to voice-soundboard).
        max_suggestions: Maximum suggestions per speaker.
        profile: Language profile for gender cue words (defaults to English).
    """

    def __init__(
        self,
        registry: Optional[VoiceRegistry] = None,
        max_suggestions: int = 3,
        profile: Optional[LanguageProfile] = None,
    ) -> None:
        self.registry = registry or DefaultVoiceRegistry()
        self.max_suggestions = max_suggestions
        self.profile = profile or get_profile("en")
        self._female_cues = _build_gender_cue_pattern(self.profile.female_cue_words)
        self._male_cues = _build_gender_cue_pattern(self.profile.male_cue_words)

    def suggest_for_speaker(
        self,
        speaker: str,
        sample_utterances: Optional[list[str]] = None,
        *,
        is_narrator: bool = False,
        already_cast: Optional[dict[str, str]] = None,
    ) -> SpeakerSuggestions:
        """
        Generate voice suggestions for a single speaker.

        Args:
            speaker: Speaker name.
            sample_utterances: Sample lines for trait inference.
            is_narrator: Whether this is the narrator role.
            already_cast: {speaker: voice_id} of already-cast speakers.

        Returns:
            SpeakerSuggestions with ranked options.
        """
        if already_cast is None:
            already_cast = {}
        if sample_utterances is None:
            sample_utterances = []

        used_voices = set(already_cast.values())

        available = self.registry.list_voices()
        if not available:
            return SpeakerSuggestions(speaker=speaker)

        # FT-CAST-005: Infer gender — name-based is primary, pronoun counting is fallback
        gender_pref = self._infer_gender(speaker, sample_utterances)

        # FT-CAST-006: Detect age and archetype cues from name + utterances
        style_prefs = self._infer_style_preferences(speaker, sample_utterances)

        # Score each voice
        scored: list[tuple[float, VoiceSuggestion]] = []

        for voice_id in available:
            info = _get_voice_info(voice_id)
            score = 0.0
            reasons = []

            # Locale match across Kokoro's 8 languages (en/ja/zh/es/fr/hi/it/pt)
            if info.language:
                voice_lang = info.language.split("-", 1)[0].lower()
                target_lang = self.profile.code.split("-", 1)[0].lower()
                if voice_lang != target_lang:
                    score -= 0.25
                    reasons.append(f"language mismatch ({voice_lang})")
                elif target_lang != "en":
                    score += 0.30
                    reasons.append(f"language match ({target_lang})")

            # Gender match
            if gender_pref and info.gender == gender_pref:
                score += 0.3
                reasons.append(f"gender match ({gender_pref})")
            elif gender_pref and info.gender != "unknown" and info.gender != gender_pref:
                score -= 0.5
                reasons.append(f"gender mismatch ({info.gender})")

            # Role match (narrator vs dialogue)
            if is_narrator and "narrator" in info.tags:
                score += 0.4
                reasons.append("narrator voice")
            elif not is_narrator and "dialogue" in info.tags:
                score += 0.2
                reasons.append("dialogue voice")

            # Clarity bonus for narrator
            if is_narrator and info.style in ("calm", "neutral"):
                score += 0.1
                reasons.append(f"{info.style} style")

            # FT-CAST-006: Age/archetype style preference scoring
            for pref_key in style_prefs:
                pref = _STYLE_PREFERENCE.get(pref_key)
                if not pref:
                    continue
                # Style match bonus
                if info.style == pref.get("style"):
                    score += 0.15
                    reasons.append(f"{pref_key} style match")
                # Tag overlap bonus
                bonus_tags = pref.get("tags_bonus", set())
                tag_overlap = bonus_tags & set(info.tags)
                if tag_overlap:
                    score += 0.1 * len(tag_overlap)
                    reasons.append(f"{pref_key} tag match ({', '.join(tag_overlap)})")

            # Diversity penalty (avoid reuse)
            if voice_id in used_voices:
                score -= 0.6
                reasons.append("already assigned to another speaker")

            # Known voice bonus
            if voice_id in _VOICE_NOTES:
                score += 0.05
                reasons.append("curated voice")

            reason_str = "; ".join(reasons) if reasons else "default suggestion"

            # Low-confidence flag: the pick has no real matching signal when
            # every reason it carries is a baseline ("default suggestion" /
            # "curated voice"). Derived from the RAW reasons, not the
            # normalized score (which floors a no-signal pick at ~0.50 and
            # makes a blind guess look like a real match).
            effective_reasons = reasons or ["default suggestion"]
            low_confidence = all(r in _BASELINE_REASONS for r in effective_reasons)

            scored.append((
                score,
                VoiceSuggestion(
                    voice_id=voice_id,
                    score=max(0.0, min(1.0, (score + 1.0) / 2.0)),  # normalize to 0-1
                    reason=reason_str,
                    tags=info.tags,
                    low_confidence=low_confidence,
                ),
            ))

        # Sort by score descending, then voice_id for determinism
        scored.sort(key=lambda x: (-x[0], x[1].voice_id))

        suggestions = [s for _, s in scored[:self.max_suggestions]]

        # Log top-3 scores for debugging (B-015)
        if suggestions:
            top3 = [(s.voice_id, f"{s.score:.2f}") for s in suggestions[:3]]
            logger.debug("Suggestions for %r: %s", speaker, top3)

        return SpeakerSuggestions(speaker=speaker, suggestions=suggestions)

    def suggest_all(
        self,
        speakers: list[str],
        speaker_utterances: Optional[dict[str, list[str]]] = None,
        already_cast: Optional[dict[str, str]] = None,
    ) -> list[SpeakerSuggestions]:
        """
        Generate suggestions for all speakers.

        Args:
            speakers: List of speaker names.
            speaker_utterances: {speaker: [sample_lines]}.
            already_cast: {speaker: voice_id} of already-cast speakers.

        Returns:
            List of SpeakerSuggestions, one per speaker.
        """
        if already_cast is None:
            already_cast = {}
        if speaker_utterances is None:
            speaker_utterances = {}

        results = []
        # Track which voices we've suggested to avoid duplicates
        cast_so_far = dict(already_cast)

        for speaker in speakers:
            is_narrator = speaker.lower() in ("narrator", "narration")
            samples = speaker_utterances.get(speaker, [])

            suggestions = self.suggest_for_speaker(
                speaker,
                sample_utterances=samples,
                is_narrator=is_narrator,
                already_cast=cast_so_far,
            )
            results.append(suggestions)

            # Record top suggestion as pseudo-cast for diversity
            if suggestions.top:
                cast_so_far[speaker] = suggestions.top.voice_id

        return results

    def bulk_assign(
        self,
        speakers: list[str],
        *,
        line_counts: Optional[dict[str, int]] = None,
        speaker_utterances: Optional[dict[str, list[str]]] = None,
        voice_pools: Optional[dict[str, list[str]]] = None,
        major_line_threshold: int = 10,
        already_cast: Optional[dict[str, str]] = None,
    ) -> dict[str, str]:
        """
        FT-CAST-021: Bulk cast-fill. Auto-assign a voice to every speaker.

        Speakers are bucketed by inferred gender (``_infer_gender``) and by
        whether their line count clears ``major_line_threshold`` (major vs minor
        roles). Each bucket round-robins through a provided voice pool, and the
        existing diversity penalty (via ``suggest_for_speaker``) is reused to
        avoid reassigning a voice that is already in use — so the same voice is
        not handed to two speakers in the same pass.

        Args:
            speakers: Speaker names to assign.
            line_counts: {speaker: line_count}. Missing speakers count as 0.
            speaker_utterances: {speaker: [sample_lines]} for gender inference.
            voice_pools: Per-bucket voice pools. Keys are bucket labels
                ("male_major", "male_minor", "female_major", "female_minor",
                "unknown_major", "unknown_minor"); a "default" key (or None) is
                the fallback pool. When None, the full registry is the pool for
                every bucket and the diversity-aware suggester picks the voice.
            major_line_threshold: Line count at/above which a speaker is "major".
            already_cast: {speaker: voice_id} pre-existing assignments, honored
                and counted toward diversity.

        Returns:
            {speaker: voice_id} — one entry per input speaker that could be
            assigned (speakers with an empty applicable pool are skipped).
        """
        line_counts = line_counts or {}
        speaker_utterances = speaker_utterances or {}
        voice_pools = voice_pools or {}

        assignments: dict[str, str] = dict(already_cast or {})
        # Per-bucket round-robin cursor.
        cursor: dict[str, int] = {}

        # Bucket the speakers deterministically (sorted) so the round-robin and
        # diversity penalty produce stable, reproducible casts.
        for speaker in sorted(speakers, key=str.casefold):
            if speaker in assignments:
                continue  # already cast — leave it

            samples = speaker_utterances.get(speaker, [])
            gender = self._infer_gender(speaker, samples) or "unknown"
            count = line_counts.get(speaker, 0)
            role = "major" if count >= major_line_threshold else "minor"
            bucket = f"{gender}_{role}"

            pool = (
                voice_pools.get(bucket)
                or voice_pools.get("default")
                or []
            )

            voice = self._assign_from_pool(
                speaker, pool, bucket, cursor, samples, assignments,
            )
            if voice is not None:
                assignments[speaker] = voice

        # Return only the speakers we were asked about (drop pre-existing extras
        # that were passed in via already_cast but not in `speakers`).
        return {s: assignments[s] for s in speakers if s in assignments}

    def _assign_from_pool(
        self,
        speaker: str,
        pool: list[str],
        bucket: str,
        cursor: dict[str, int],
        samples: list[str],
        already_cast: dict[str, str],
    ) -> Optional[str]:
        """
        Pick one voice for ``speaker`` from ``pool`` (FT-CAST-021).

        When a pool is supplied, round-robin through it but skip voices already
        used (diversity); fall back to the round-robin slot if every pool voice
        is taken. When no pool is supplied, defer to the diversity-aware
        suggester so the best-matching unused voice wins.
        """
        if not pool:
            # No explicit pool — let the suggester pick using the diversity
            # penalty against everything assigned so far.
            is_narrator = speaker.lower() in ("narrator", "narration")
            result = self.suggest_for_speaker(
                speaker,
                sample_utterances=samples,
                is_narrator=is_narrator,
                already_cast=already_cast,
            )
            return result.top.voice_id if result.top else None

        used = set(already_cast.values())
        n = len(pool)
        start = cursor.get(bucket, 0)
        # Round-robin starting at the bucket cursor, preferring an unused voice.
        chosen: Optional[str] = None
        for offset in range(n):
            candidate = pool[(start + offset) % n]
            if candidate not in used:
                chosen = candidate
                cursor[bucket] = (start + offset + 1) % n
                break
        if chosen is None:
            # Every pool voice is taken — accept reuse at the cursor slot.
            chosen = pool[start % n]
            cursor[bucket] = (start + 1) % n
        return chosen

    def _infer_gender(
        self,
        speaker: str,
        sample_utterances: list[str],
    ) -> Optional[str]:
        """
        Infer likely gender from name and utterance cues.

        FT-CAST-005: Name-based inference is the primary signal.
        Falls back to pronoun counting from sample utterances.
        """
        # FT-CAST-005: Primary signal — curated name lists
        # Extract the first name (handles "Mr. Holmes" -> "Holmes",
        # "Captain Ahab" -> "Ahab", or simple "Alice" -> "Alice")
        first_name = speaker.strip().split()[-1].casefold() if speaker.strip() else ""
        if first_name in _FEMALE_NAMES:
            logger.debug("Name-based gender: %r -> female (curated list)", speaker)
            return "female"
        if first_name in _MALE_NAMES:
            logger.debug("Name-based gender: %r -> male (curated list)", speaker)
            return "male"

        # Fallback: pronoun counting from utterance context
        # Cap to first 5000 chars to avoid excessive regex work (B-014)
        combined = " ".join(sample_utterances)[:5000]

        female_score = len(self._female_cues.findall(combined))
        male_score = len(self._male_cues.findall(combined))

        if female_score > male_score + 1:
            return "female"
        elif male_score > female_score + 1:
            return "male"

        return None

    def _infer_style_preferences(
        self,
        speaker: str,
        sample_utterances: list[str],
    ) -> list[str]:
        """
        FT-CAST-006: Detect age cues and archetype keywords.

        Returns a list of style preference keys (e.g. ["young", "commanding"])
        that map to voice style bonuses via _STYLE_PREFERENCE.
        """
        prefs: list[str] = []
        # Combine speaker name + sample text for keyword scanning
        combined = (speaker + " " + " ".join(sample_utterances)[:3000]).casefold()

        # Age cue detection
        seen_age: set[str] = set()
        for keyword, age_class in _AGE_KEYWORDS.items():
            if age_class not in seen_age and re.search(rf"\b{re.escape(keyword)}\b", combined):
                prefs.append(age_class)
                seen_age.add(age_class)
                logger.debug("FT-CAST-006: age cue %r -> %r for %r", keyword, age_class, speaker)

        # Archetype detection
        seen_archetype: set[str] = set()
        for keyword, arch_class in _ARCHETYPE_KEYWORDS.items():
            if arch_class not in seen_archetype and re.search(rf"\b{re.escape(keyword)}\b", combined):
                prefs.append(arch_class)
                seen_archetype.add(arch_class)
                logger.debug("FT-CAST-006: archetype %r -> %r for %r", keyword, arch_class, speaker)

        return prefs


# ---------------------------------------------------------------------------
# FT-CAST-010: Voice audition helper
# ---------------------------------------------------------------------------

def audition_voices(
    speaker: str,
    casting: CastingTable,
    sample_utterances: list[str],
    registry: Optional[VoiceRegistry] = None,
) -> list[dict]:
    """
    Return top 5 voice suggestions for a speaker with audition data.

    Provides the data backing the CLI ``audiobooker audition`` command.

    Args:
        speaker: Speaker name to audition voices for.
        casting: CastingTable for context (already-cast speakers used
                 for diversity scoring).
        sample_utterances: Sample dialogue lines for trait inference.
        registry: Optional VoiceRegistry override (defaults to
                  DefaultVoiceRegistry).

    Returns:
        List of up to 5 dicts, each with keys:
            - voice_id: str
            - gender: str
            - style: str
            - sample_text: str (first utterance truncated to 100 chars)
            - score: float (0.0-1.0)
            - low_confidence: bool (no real matching signal — a baseline guess)
    """
    suggester = VoiceSuggester(
        registry=registry,
        max_suggestions=5,
    )

    # Build already-cast map from casting table
    already_cast: dict[str, str] = {}
    for key, char in casting.characters.items():
        # models.Character names the field `voice`, not `voice_id`. Reading
        # `voice_id` raised AttributeError for every already-cast character —
        # i.e. the ordinary `audiobooker audition` workflow.
        if char.voice:
            already_cast[key] = char.voice

    is_narrator = speaker.lower() in ("narrator", "narration")
    result = suggester.suggest_for_speaker(
        speaker,
        sample_utterances=sample_utterances,
        is_narrator=is_narrator,
        already_cast=already_cast,
    )

    sample_text = ""
    if sample_utterances:
        sample_text = sample_utterances[0][:100]

    audition_list: list[dict] = []
    for suggestion in result.suggestions:
        info = _get_voice_info(suggestion.voice_id)
        audition_list.append({
            "voice_id": suggestion.voice_id,
            "gender": info.gender,
            "style": info.style,
            "sample_text": sample_text,
            "score": suggestion.score,
            "low_confidence": suggestion.low_confidence,
        })

    return audition_list


# ---------------------------------------------------------------------------
# FT-CAST-021: Bulk cast-fill helper (backs the ``cast-fill`` CLI command)
# ---------------------------------------------------------------------------

_NARRATOR_SPEAKERS = frozenset({"narrator", "narration"})


def bulk_fill_voices(
    project: "AudiobookProject",
    *,
    voices: Optional[list[str]] = None,
    narrator: Optional[str] = None,
    minor_voice: Optional[str] = None,
    minor_threshold: int = 5,
    gender: Optional[str] = None,
    overwrite: bool = False,
) -> dict[str, str]:
    """Bulk-assign voices to a project's detected speakers (FT-CAST-021).

    Casting-owned helper behind ``audiobooker cast-fill``. Resolves every
    detected speaker to a voice from the supplied explicit pools and applies
    the assignment to ``project`` via :meth:`AudiobookProject.cast` (the caller
    saves the project). Returns ``{speaker: voice_id}`` for every speaker that
    was (re)assigned in this pass.

    The actual round-robin + diversity scoring is delegated to
    :meth:`VoiceSuggester.bulk_assign`; this wrapper only maps the CLI's
    flag-shaped pools onto that method's per-bucket pools and handles the
    narrator role explicitly.

    Args:
        project: Loaded project with compiled chapters (speakers + line counts
            are read from ``project.chapters``).
        voices: Round-robin pool for ordinary (major) speakers.
        narrator: Voice for the narrator role. Assigned directly, outside the
            gendered round-robin.
        minor_voice: Voice for minor speakers (<= ``minor_threshold`` lines).
            Falls back to ``voices`` when not given.
        minor_threshold: Line count at/under which a speaker counts as minor.
        gender: Restrict the round-robin to speakers whose inferred gender
            matches (``"male"``/``"female"``). ``None`` fills every speaker.
        overwrite: Also reassign speakers that are already cast.

    Returns:
        ``{speaker: voice_id}`` for the speakers assigned in this pass.
    """
    casting = project.casting

    # Per-speaker line counts and sample utterances, keyed by the RAW speaker
    # name (the same keys bulk_assign round-robins over).
    line_counts: dict[str, int] = {}
    speaker_utterances: dict[str, list[str]] = {}
    for chapter in project.chapters:
        for utt in chapter.utterances:
            line_counts[utt.speaker] = line_counts.get(utt.speaker, 0) + 1
            speaker_utterances.setdefault(utt.speaker, []).append(utt.text)

    def _already_cast(name: str) -> bool:
        char = casting.characters.get(casting.normalize_key(name))
        return char is not None and bool(char.voice)

    detected = sorted(project.get_detected_speakers())
    assignments: dict[str, str] = {}

    # Narrator role — assigned directly, not through the gendered pools.
    narrator_speakers = [s for s in detected if s.lower() in _NARRATOR_SPEAKERS]
    if narrator:
        for speaker in narrator_speakers:
            if overwrite or not _already_cast(speaker):
                project.cast(speaker, narrator)
                assignments[speaker] = narrator

    # Everyone else goes through the diversity-aware round-robin.
    remaining = [s for s in detected if s.lower() not in _NARRATOR_SPEAKERS]
    pool_major = list(voices or [])
    pool_minor = [minor_voice] if minor_voice else list(pool_major)

    if pool_major or pool_minor:
        voice_pools: dict[str, list[str]] = {}
        # Restricting to one gender means only that gender's buckets carry a
        # pool; speakers inferred as the other gender get an empty pool and are
        # left untouched (the documented "restrict the round-robin" behavior).
        bucket_genders = [gender] if gender else ["male", "female", "unknown"]
        for bucket_gender in bucket_genders:
            if pool_major:
                voice_pools[f"{bucket_gender}_major"] = pool_major
            if pool_minor:
                voice_pools[f"{bucket_gender}_minor"] = pool_minor
        if not gender and pool_major:
            voice_pools["default"] = pool_major

        # Honor existing casts for diversity; only reassign them with overwrite.
        existing: dict[str, str] = {}
        for speaker in remaining:
            char = casting.characters.get(casting.normalize_key(speaker))
            if char is not None and char.voice:
                existing[speaker] = char.voice

        targets = (
            remaining if overwrite
            else [s for s in remaining if not _already_cast(s)]
        )

        suggester = VoiceSuggester(profile=None)
        result = suggester.bulk_assign(
            targets,
            line_counts=line_counts,
            speaker_utterances=speaker_utterances,
            voice_pools=voice_pools,
            # bulk_assign's "major" is count >= threshold; our "minor" is
            # count <= minor_threshold, so major starts one line above it.
            major_line_threshold=minor_threshold + 1,
            already_cast={} if overwrite else existing,
        )
        for speaker, voice_id in result.items():
            project.cast(speaker, voice_id)
            assignments[speaker] = voice_id

    return assignments
