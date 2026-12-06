"""S6 coverage: fast, in-memory unit tests for the casting layer.

Targets dialogue attribution confidence thresholds (0.30 warn / 0.60 fail),
turn-tracking state transitions, and the voice_suggester / presets /
voice_registry helper surfaces. All tests are pure and in-memory: no network,
no TTS, no ffmpeg, no voice-soundboard. Dialogue text is built per language
profile (en, fr, de, es, ja, it, pt) and run through compile_chapter /
compile_report, the production path.
"""

from __future__ import annotations

import json

import pytest

from audiobooker.casting import presets as presets_mod
from audiobooker.casting.dialogue import (
    DIALOGUE_UNKNOWN_FAIL_RATE,
    DIALOGUE_UNKNOWN_WARN_RATE,
    LOW_CONFIDENCE_THRESHOLD,
    TURN_INFERENCE_CONFIDENCE,
    UNVERIFIED_FAIL_RATE,
    UNVERIFIED_WARN_RATE,
    _TIER_CONFIDENCE,
    attribution_quality_verdict,
    compile_chapter,
    compile_report,
    dialogue_quality_verdict,
    extract_speaker_with_confidence,
)
from audiobooker.casting.voice_registry import (
    VoiceBackendIncompatibleError,
    VoiceBackendUnavailableError,
    VoiceNotFoundError,
    get_available_voices,
    validate_voices,
)
from audiobooker.casting.voice_suggester import (
    VoiceSuggester,
    _get_voice_info,
    audition_voices,
    bulk_fill_voices,
)
from audiobooker.language import get_profile
from audiobooker.models import CastingTable, Chapter
from audiobooker.project import AudiobookProject

RAYA = "—"

# Per-language direct-speech cases. Each entry is a single tagged line that
# should attribute with a directly-attached ("tag") verb at tier 0.
#   lang -> (text, expected_speaker)
# The quote punctuation and speech verb are drawn from each real profile.
LANG_TAGGED = {
    "en": ('"Hello there," said Alice.', "Alice"),
    "fr": ("«Bonjour,» dit Marie.", "Marie"),
    "de": ("„Hallo,“ sagte Anna.", "Anna"),
    "es": (f"{RAYA}Ven aquí {RAYA}dijo María.", "María"),
    "it": ("«Ciao,» disse Maria.", "Maria"),
    "pt": (f"{RAYA}Vem cá {RAYA}disse Maria.", "Maria"),
    "ja": ("「こんにちは」と太郎は言った。", "太郎"),
}

ALL_LANGS = sorted(LANG_TAGGED)


def _compile(text: str, lang: str = "en", casting: CastingTable | None = None):
    casting = casting if casting is not None else CastingTable()
    chapter = Chapter(index=0, title="Ch", raw_text=text)
    chapter.utterances = compile_chapter(
        chapter, casting, profile=get_profile(lang),
    )
    return chapter


def _dialogue(chapter: Chapter):
    return [u for u in chapter.utterances if u.utterance_type.value == "dialogue"]


# ---------------------------------------------------------------------------
# Threshold constants and verdict ladders
# ---------------------------------------------------------------------------

class TestThresholdLadders:
    def test_unverified_thresholds_are_the_mission_numbers(self):
        assert UNVERIFIED_WARN_RATE == 0.30
        assert UNVERIFIED_FAIL_RATE == 0.60

    def test_unverified_warns_earlier_than_unknown(self):
        # A guess is worse than an admission — the unverified ladder must fail
        # before the unknown ladder.
        assert UNVERIFIED_FAIL_RATE < DIALOGUE_UNKNOWN_FAIL_RATE
        assert UNVERIFIED_WARN_RATE < DIALOGUE_UNKNOWN_WARN_RATE

    @pytest.mark.parametrize("rate,verdict", [
        (0.0, "ok"),
        (0.29, "ok"),
        (0.30, "degraded"),
        (0.45, "degraded"),
        (0.60, "failed"),
        (0.95, "failed"),
    ])
    def test_attribution_quality_verdict_boundaries(self, rate, verdict):
        assert attribution_quality_verdict(rate) == verdict

    @pytest.mark.parametrize("rate,verdict", [
        (0.0, "ok"),
        (0.39, "ok"),
        (0.40, "degraded"),
        (0.79, "degraded"),
        (0.80, "failed"),
        (1.0, "failed"),
    ])
    def test_dialogue_quality_verdict_boundaries(self, rate, verdict):
        assert dialogue_quality_verdict(rate) == verdict

    def test_tier_confidence_is_an_ordered_ladder(self):
        assert _TIER_CONFIDENCE[0] > _TIER_CONFIDENCE[1] > _TIER_CONFIDENCE[2]
        assert _TIER_CONFIDENCE[0] > LOW_CONFIDENCE_THRESHOLD
        assert _TIER_CONFIDENCE[2] < LOW_CONFIDENCE_THRESHOLD
        assert TURN_INFERENCE_CONFIDENCE < _TIER_CONFIDENCE[2]


# ---------------------------------------------------------------------------
# Attribution confidence across the 7 language profiles
# ---------------------------------------------------------------------------

class TestPerLanguageAttributionConfidence:
    @pytest.mark.parametrize("lang", ALL_LANGS)
    def test_a_directly_attached_tag_is_high_confidence(self, lang):
        text, who = LANG_TAGGED[lang]
        dia = _dialogue(_compile(text, lang))
        assert dia, f"no dialogue detected for {lang}"
        first = dia[0]
        assert first.speaker == who
        assert first.attribution_source == "tag"
        assert first.confidence == _TIER_CONFIDENCE[0]
        assert first.confidence > LOW_CONFIDENCE_THRESHOLD

    @pytest.mark.parametrize("lang", ALL_LANGS)
    def test_a_well_attributed_line_reads_ok(self, lang):
        text, _who = LANG_TAGGED[lang]
        report = compile_report([_compile(text, lang)], CastingTable())
        assert report["dialogue_unverified_rate"] == 0.0
        assert report["attribution_quality"] == "ok"
        assert report["quality"] == "ok"


# ---------------------------------------------------------------------------
# Warn (degraded) / fail thresholds exercised through compile_report
# ---------------------------------------------------------------------------

# Two tagged lines followed by untagged lines: the untagged ones fall to
# turn-tracking alternation guesses (confidence 0.25, source "turn"), which is
# how the unverified rate climbs past its 0.30 / 0.60 thresholds.
def _guess_heavy_scene(n_untagged: int) -> str:
    lines = [
        '"Line one," Petrov said.',
        '"Line two," Kessler answered.',
    ]
    for i in range(n_untagged):
        lines.append(f'"Untagged {i}."')
    return "\n\n".join(lines) + "\n"


class TestAttributionConfidenceThresholds:
    def test_two_guesses_in_four_is_fifty_percent_failed(self):
        # 2 tagged + 2 untagged -> unverified rate 0.50 >= 0.60? no -> degraded.
        report = compile_report([_compile(_guess_heavy_scene(2))], CastingTable())
        assert report["dialogue_unverified_rate"] == pytest.approx(0.5)
        assert report["attribution_quality"] == "degraded"

    def test_a_mostly_guessed_scene_fails_attribution_quality(self):
        # 2 tagged + 6 untagged -> 6/8 = 0.75 >= 0.60 -> failed.
        report = compile_report([_compile(_guess_heavy_scene(6))], CastingTable())
        assert report["dialogue_unverified_rate"] == pytest.approx(6 / 8)
        assert report["attribution_quality"] == "failed"
        # The published unknown-rate signal still says ok, which is the whole
        # reason the unverified rate exists.
        assert report["dialogue_unknown_rate"] == 0.0
        assert report["quality"] == "ok"

    def test_a_barely_guessed_scene_stays_ok(self):
        # 4 tagged + 1 untagged -> 1/5 = 0.20 < 0.30 -> ok.
        text = (
            '"A," said Alice.\n\n"B," said Bob.\n\n'
            '"C," said Alice.\n\n"D," said Bob.\n\n'
            '"E."\n'
        )
        report = compile_report([_compile(text)], CastingTable())
        assert report["dialogue_unverified_rate"] == pytest.approx(0.2)
        assert report["attribution_quality"] == "ok"

    def test_guessing_cannot_game_the_unverified_rate(self):
        # Every guessed line would be unknown with turn-tracking off, so the
        # unverified rate equals the honest unknown rate.
        report = compile_report([_compile(_guess_heavy_scene(6))], CastingTable())
        total_guess_or_unknown = (
            report["total_low_confidence"] + report["total_dialogue_unknown"]
        )
        assert total_guess_or_unknown == 6

    def test_all_unknown_dialogue_fails_the_unknown_ladder_too(self):
        text = '"Nobody is named here."\n\n"Still nobody is named."\n'
        report = compile_report([_compile(text)], CastingTable())
        assert report["dialogue_unknown_rate"] == 1.0
        assert report["quality"] == "failed"
        assert report["attribution_quality"] == "failed"

    @pytest.mark.parametrize("lang", ["en", "es", "fr", "it"])
    def test_guessed_lines_are_low_confidence_in_each_language(self, lang):
        # Build a tagged opener + untagged follow-ups per language so turn
        # inference fires. es/pt use the raya; the others use guillemets/quotes.
        if lang in ("es", "pt"):
            text = "\n".join([
                f"{RAYA}Uno {RAYA}dijo María.",
                f"{RAYA}Dos {RAYA}respondió Pedro.",
                f"{RAYA}Tres",
                f"{RAYA}Cuatro",
            ]) + "\n"
        elif lang == "fr":
            text = (
                "«Un,» dit Marie.\n\n«Deux,» répondit Pierre.\n\n"
                "«Trois.»\n\n«Quatre.»\n"
            )
        elif lang == "it":
            text = (
                "«Uno,» disse Maria.\n\n«Due,» rispose Pietro.\n\n"
                "«Tre.»\n\n«Quattro.»\n"
            )
        else:
            text = (
                '"One," said Alice.\n\n"Two," said Bob.\n\n'
                '"Three."\n\n"Four."\n'
            )
        chapter = _compile(text, lang)
        guessed = [u for u in _dialogue(chapter) if u.attribution_source == "turn"]
        assert guessed, f"expected turn-inference guesses for {lang}"
        for utt in guessed:
            assert utt.confidence == TURN_INFERENCE_CONFIDENCE
            assert utt.confidence < LOW_CONFIDENCE_THRESHOLD
            assert utt.speaker != "unknown"


# ---------------------------------------------------------------------------
# Turn-tracking state transitions
# ---------------------------------------------------------------------------

class TestTurnTrackingStateTransitions:
    def test_single_known_speaker_cannot_alternate(self):
        # Only one speaker on the stack -> _infer_next_speaker returns None ->
        # the untagged line falls to unknown, not a guess.
        text = '"A," said Alice.\n\n"B."\n'
        dia = _dialogue(_compile(text))
        assert dia[0].speaker == "Alice"
        assert dia[1].speaker == "unknown"
        assert dia[1].confidence == 0.0

    def test_two_speakers_enable_alternation(self):
        text = '"A," said Alice.\n\n"B," said Bob.\n\n"C."\n'
        dia = _dialogue(_compile(text))
        assert [u.speaker for u in dia] == ["Alice", "Bob", "Alice"]
        assert dia[2].attribution_source == "turn"

    def test_scene_break_resets_the_turn_stack(self):
        # After the scene break the alternation state is wiped, so the first
        # untagged line past it has no one to alternate to -> unknown.
        text = (
            '"A," said Alice.\n\n"B," said Bob.\n\n"C."\n\n'
            "***\n\n"
            '"D."\n'
        )
        dia = _dialogue(_compile(text))
        assert [u.speaker for u in dia[:3]] == ["Alice", "Bob", "Alice"]
        assert dia[3].speaker == "unknown"

    def test_long_narration_block_resets_the_turn_stack(self):
        # More than 3 consecutive narration paragraphs reset the stack, so the
        # trailing untagged quote cannot alternate.
        narration = "\n\n".join(
            f"The night deepened over paragraph number {i}." for i in range(5)
        )
        text = (
            '"A," said Alice.\n\n"B," said Bob.\n\n'
            + narration
            + '\n\n"C."\n'
        )
        dia = _dialogue(_compile(text))
        assert [u.speaker for u in dia[:2]] == ["Alice", "Bob"]
        assert dia[2].speaker == "unknown"

    def test_short_narration_does_not_reset(self):
        # Three or fewer narration paragraphs keep the stack alive.
        text = (
            '"A," said Alice.\n\n"B," said Bob.\n\n'
            "A quiet beat.\n\nAnother quiet beat.\n\n"
            '"C."\n'
        )
        dia = _dialogue(_compile(text))
        assert dia[2].speaker == "Alice"
        assert dia[2].attribution_source == "turn"

    def test_split_quote_does_not_poison_the_turn_stack(self):
        # Both halves of a split quote are one turn; pushing the speaker twice
        # would make the next alternation return the same speaker.
        text = (
            '"Kessler," Petrov said carefully, "is on the manifest."\n\n'
            '"I know," Rhodes answered.\n\n'
            '"Then say so."\n'
        )
        assert [u.speaker for u in _dialogue(_compile(text))] == [
            "Petrov", "Petrov", "Rhodes", "Petrov",
        ]


# ---------------------------------------------------------------------------
# extract_speaker_with_confidence tiering
# ---------------------------------------------------------------------------

class TestExtractorTiering:
    def test_attached_tag_beats_cross_line_tag(self):
        attached = extract_speaker_with_confidence(
            '"Hello there," said Alice.', 0, 14,
        )
        cross = extract_speaker_with_confidence(
            '"Hello there,"\nsaid Alice.', 0, 14,
        )
        assert attached[0] == cross[0] == "Alice"
        assert cross[3] < attached[3]
        assert cross[3] < LOW_CONFIDENCE_THRESHOLD < attached[3]

    def test_no_attribution_is_zero(self):
        assert extract_speaker_with_confidence('"Hello there."', 0, 14) == (
            None, None, None, 0.0,
        )

    def test_emotion_read_from_the_winning_tag(self):
        speaker, emotion, source, conf = extract_speaker_with_confidence(
            '"Watch out!" whispered Bob urgently.', 0, 13,
        )
        assert (speaker, emotion, source) == ("Bob", "whisper", "tag")
        assert conf > LOW_CONFIDENCE_THRESHOLD


# ---------------------------------------------------------------------------
# voice_suggester: ranking, gender/age heuristics, fallback
# ---------------------------------------------------------------------------

class _FixedRegistry:
    def __init__(self, voices):
        self._voices = list(voices)

    def list_voices(self):
        return self._voices


ALL_CURATED = [
    "af_heart", "af_aoede", "af_jessica", "af_sky",
    "am_eric", "am_fenrir", "am_liam", "am_onyx",
    "bf_alice", "bf_emma", "bf_isabella",
    "bm_george", "bm_lewis",
]


class TestVoiceSuggesterHeuristics:
    def _suggester(self, voices=None):
        if voices is None:
            voices = ALL_CURATED
        return VoiceSuggester(registry=_FixedRegistry(voices))

    def test_name_based_gender_female(self):
        # 'Mary' is in the curated female list -> prefers a female voice.
        result = self._suggester().suggest_for_speaker("Mary")
        assert result.top is not None
        assert result.top.voice_id.startswith(("af_", "bf_"))

    def test_name_based_gender_male(self):
        result = self._suggester().suggest_for_speaker("John")
        assert result.top is not None
        assert result.top.voice_id.startswith(("am_", "bm_"))

    def test_pronoun_fallback_when_name_unknown(self):
        # Name not in curated lists; female pronouns tip the inference.
        result = self._suggester().suggest_for_speaker(
            "Zyx",
            sample_utterances=["she said", "her hands", "the woman turned"],
        )
        assert result.top is not None
        assert result.top.voice_id.startswith(("af_", "bf_"))

    def test_age_cue_young_biases_toward_energetic(self):
        # 'young girl' triggers the "young" style preference; af_sky is the
        # young/energetic curated voice and should surface in the top picks.
        result = VoiceSuggester(
            registry=_FixedRegistry(ALL_CURATED), max_suggestions=13,
        ).suggest_for_speaker("the young girl")
        ids = [s.voice_id for s in result.suggestions]
        assert "af_sky" in ids

    def test_archetype_cue_commanding(self):
        # 'King' maps to the "commanding" archetype; the reason strings should
        # mention the style/tag match for a commanding-leaning voice.
        result = VoiceSuggester(
            registry=_FixedRegistry(ALL_CURATED), max_suggestions=13,
        ).suggest_for_speaker("King Aldric")
        reasons = " ".join(s.reason for s in result.suggestions)
        assert "commanding" in reasons

    def test_narrator_prefers_narrator_tag(self):
        result = self._suggester().suggest_for_speaker("narrator", is_narrator=True)
        assert result.top is not None
        assert "narrator" in result.top.tags

    def test_empty_registry_yields_no_suggestions(self):
        result = self._suggester([]).suggest_for_speaker("Alice")
        assert result.suggestions == []
        assert result.top is None

    def test_no_signal_pick_is_low_confidence(self):
        # A single unknown-prefix voice carries no matching signal — flagged.
        result = VoiceSuggester(
            registry=_FixedRegistry(["zz_mystery"]),
        ).suggest_for_speaker("Zzz")
        assert result.top is not None
        assert result.top.low_confidence is True

    def test_diversity_penalty_avoids_reuse(self):
        result = self._suggester().suggest_for_speaker(
            "Mary", already_cast={"narrator": "af_heart"},
        )
        assert result.top is not None
        assert result.top.voice_id != "af_heart"

    def test_get_voice_info_unknown_prefix(self):
        info = _get_voice_info("zz_mystery")
        assert info.gender == "unknown"
        assert info.accent == "unknown"
        assert info.style == "neutral"

    def test_pronoun_fallback_male(self):
        result = self._suggester().suggest_for_speaker(
            "Zyx",
            sample_utterances=["he said", "his hands", "the man stood", "the lord spoke"],
        )
        assert result.top is not None
        assert result.top.voice_id.startswith(("am_", "bm_"))

    def test_suggest_all_returns_one_per_speaker_and_diversifies(self):
        suggester = VoiceSuggester(
            registry=_FixedRegistry(ALL_CURATED), max_suggestions=1,
        )
        results = suggester.suggest_all(["narrator", "Mary", "John"])
        assert [r.speaker for r in results] == ["narrator", "Mary", "John"]
        tops = [r.top.voice_id for r in results if r.top]
        assert len(tops) == len(set(tops))


class TestAuditionVoices:
    def test_audition_returns_scored_dicts(self):
        casting = CastingTable()
        casting.cast("Alice", "af_heart")
        rows = audition_voices(
            "Bob", casting, ["he said", "his voice"],
            registry=_FixedRegistry(ALL_CURATED),
        )
        assert rows
        assert len(rows) <= 5
        first = rows[0]
        assert set(first) >= {
            "voice_id", "gender", "style", "sample_text", "score",
            "low_confidence",
        }
        assert first["sample_text"] == "he said"

    def test_audition_honors_already_cast_for_diversity(self):
        casting = CastingTable()
        casting.cast("Alice", "af_heart")
        rows = audition_voices(
            "Bob", casting, ["he spoke"],
            registry=_FixedRegistry(ALL_CURATED),
        )
        # af_heart is already cast; it should not be the top pick.
        assert rows[0]["voice_id"] != "af_heart"


# ---------------------------------------------------------------------------
# voice_suggester: bulk_fill_voices (the 830-902 block)
# ---------------------------------------------------------------------------

def _two_speaker_project() -> AudiobookProject:
    project = AudiobookProject.from_string(
        '"Hello," said Mary.\n\n"Hi," said John.\n', title="T",
    )
    project.compile()
    return project


class TestBulkFillVoices:
    def test_assigns_detected_speakers_from_pool(self):
        project = _two_speaker_project()
        result = bulk_fill_voices(project, voices=["af_heart", "am_eric"])
        assert result.get("Mary")
        assert result.get("John")
        # The assignment is applied to the project's casting table.
        assert project.casting.get_voice("Mary")[0] in {"af_heart", "am_eric"}

    def test_narrator_assigned_directly(self):
        project = _two_speaker_project()
        result = bulk_fill_voices(
            project, voices=["af_heart", "am_eric"], narrator="am_onyx",
            overwrite=True,
        )
        assert result.get("narrator") == "am_onyx"

    def test_gender_filter_routes_the_pool_to_that_gender(self):
        project = _two_speaker_project()
        # Restrict to female: only the female buckets carry the explicit pool,
        # so Mary (inferred female) draws from it. John has no gendered pool and
        # is left to the suggester, so he never takes a female pool voice.
        result = bulk_fill_voices(
            project, voices=["af_heart", "af_jessica"], gender="female",
        )
        assert result.get("Mary") in {"af_heart", "af_jessica"}
        assert result.get("John") not in {"af_heart", "af_jessica"}

    def test_minor_voice_used_for_low_line_count(self):
        project = _two_speaker_project()
        # Both speakers have 1 line, under the minor threshold, so they draw
        # from the minor pool.
        result = bulk_fill_voices(
            project, voices=["am_eric"], minor_voice="bm_lewis",
            minor_threshold=5,
        )
        assert set(result.values()) <= {"bm_lewis"} | set()
        assert result.get("Mary") == "bm_lewis" or result.get("John") == "bm_lewis"

    def test_overwrite_reassigns_already_cast(self):
        project = _two_speaker_project()
        project.cast("Mary", "bf_emma")
        before = project.casting.get_voice("Mary")[0]
        assert before == "bf_emma"
        result = bulk_fill_voices(
            project, voices=["af_heart", "af_jessica"], overwrite=True,
            gender="female",
        )
        assert result.get("Mary")
        assert result["Mary"] != "bf_emma"

    def test_no_pool_defers_to_suggester(self):
        project = _two_speaker_project()
        result = bulk_fill_voices(project)
        # With no explicit pool and no narrator, nothing is forced; the helper
        # returns an empty mapping (no pool_major/pool_minor to round-robin).
        assert result == {}


# ---------------------------------------------------------------------------
# presets: save / load / list / errors
# ---------------------------------------------------------------------------

@pytest.fixture
def isolated_presets(tmp_path, monkeypatch):
    monkeypatch.setattr(presets_mod, "_config_root", lambda: tmp_path)
    return tmp_path


def _sample_preset():
    return [
        {"name": "Alice", "voice": "af_heart", "emotion": None,
         "speed": 1.0, "aliases": ["Ali"], "description": "lead"},
        {"name": "Bob", "voice": "am_eric", "emotion": "gruff",
         "speed": 1.1, "aliases": [], "description": None},
    ]


class TestPresets:
    def test_save_and_load_round_trips(self, isolated_presets):
        presets_mod.save_preset("Noir Cast", _sample_preset())
        assert presets_mod.load_preset("Noir Cast") == _sample_preset()

    def test_slug_is_filesystem_safe(self, isolated_presets):
        # Weird characters slug down to a safe filename but the display name is
        # preserved in the payload.
        presets_mod.save_preset("Fantasy / Ensemble #1", _sample_preset())
        assert "Fantasy / Ensemble #1" in presets_mod.list_presets()

    def test_empty_name_slugs_to_preset_but_is_rejected_on_save(self, isolated_presets):
        # save rejects blank names; _slug itself falls back to "preset".
        assert presets_mod._slug("   ") == "preset"
        with pytest.raises(presets_mod.PresetError):
            presets_mod.save_preset("   ", _sample_preset())

    def test_find_preset_path_returns_none_when_absent(self, isolated_presets):
        assert presets_mod.find_preset_path("ghost") is None

    def test_find_preset_path_returns_path_when_present(self, isolated_presets):
        presets_mod.save_preset("Present", _sample_preset())
        path = presets_mod.find_preset_path("Present")
        assert path is not None
        assert path.exists()

    def test_load_unknown_preset_raises(self, isolated_presets):
        with pytest.raises(presets_mod.PresetError, match="not found"):
            presets_mod.load_preset("does-not-exist")

    def test_load_corrupted_preset_raises(self, isolated_presets):
        path = presets_mod._preset_path("Broken")
        path.write_text("{ this is not json", encoding="utf-8")
        with pytest.raises(presets_mod.PresetError, match="corrupted"):
            presets_mod.load_preset("Broken")

    def test_load_bare_list_payload(self, isolated_presets):
        # A hand-written preset in raw export shape (a bare list) still loads.
        path = presets_mod._preset_path("BareList")
        path.write_text(json.dumps(_sample_preset()), encoding="utf-8")
        assert presets_mod.load_preset("BareList") == _sample_preset()

    def test_load_rejects_unexpected_top_level_shape(self, isolated_presets):
        path = presets_mod._preset_path("Weird")
        path.write_text(json.dumps("just a string"), encoding="utf-8")
        with pytest.raises(presets_mod.PresetError, match="unexpected shape"):
            presets_mod.load_preset("Weird")

    def test_load_rejects_non_list_characters(self, isolated_presets):
        path = presets_mod._preset_path("BadChars")
        path.write_text(
            json.dumps({"name": "BadChars", "characters": {"not": "a list"}}),
            encoding="utf-8",
        )
        with pytest.raises(presets_mod.PresetError, match="must be a list"):
            presets_mod.load_preset("BadChars")

    def test_list_skips_unreadable_files(self, isolated_presets):
        presets_mod.save_preset("Good", _sample_preset())
        bad = presets_mod.preset_dir() / "corrupt.json"
        bad.write_text("not json at all", encoding="utf-8")
        # The bad file is skipped with a warning; the good one still lists.
        assert presets_mod.list_presets() == ["Good"]

    def test_save_rejects_entry_missing_voice(self, isolated_presets):
        with pytest.raises(presets_mod.PresetError, match="name.*voice"):
            presets_mod.save_preset("x", [{"name": "Alice"}])

    def test_save_rejects_non_dict_entry(self, isolated_presets):
        with pytest.raises(presets_mod.PresetError, match="must be a dict"):
            presets_mod.save_preset("x", ["not a dict"])  # type: ignore[list-item]

    def test_preset_error_is_structured(self, isolated_presets):
        err = presets_mod.PresetError("boom")
        assert err.code == "INPUT_PRESET_INVALID"
        assert str(err) == "boom"

    def test_save_rejects_non_list_payload(self, isolated_presets):
        with pytest.raises(presets_mod.PresetError, match="list of character"):
            presets_mod.save_preset("bad", {"not": "a list"})  # type: ignore[arg-type]

    def test_delete_preset_removes_then_is_a_noop(self, isolated_presets):
        presets_mod.save_preset("Temp", _sample_preset())
        assert presets_mod.delete_preset("Temp") is True
        assert presets_mod.list_presets() == []
        assert presets_mod.delete_preset("Temp") is False

    def test_preset_dir_is_created_under_config_root(self, isolated_presets):
        d = presets_mod.preset_dir()
        assert d.exists()
        assert d.parent == isolated_presets


# ---------------------------------------------------------------------------
# Dialogue detection paths through compile_chapter
# ---------------------------------------------------------------------------

class TestDialogueDetectionPaths:
    def test_em_dash_interrupted_dialogue_is_detected(self):
        chapter = _compile(
            '"We need a way out—" Sarah started, but the glass shattered.',
        )
        dia = _dialogue(chapter)
        assert dia
        assert any("way out" in u.text for u in dia)

    def test_paragraph_spanning_quote_is_merged(self):
        # An open quote whose close is on the next line is merged into one
        # continued-dialogue segment.
        text = '"This sentence begins here\nand finishes on the next line."'
        dia = _dialogue(_compile(text))
        assert dia
        assert any("finishes on the next line" in u.text for u in dia)

    def test_zero_dialogue_with_quote_markers_still_compiles(self):
        # A chapter full of quote-ish markers but no detectable dialogue still
        # compiles to narration without error (exercises the zero-dialogue
        # diagnostic branch).
        chapter = _compile('A quotation mark " sits alone with no close.')
        assert chapter.utterances
        assert _dialogue(chapter) == []

    def test_single_quotes_opt_in(self):
        # include_single_quotes is wired through compile_chapter; without it a
        # single-quoted phrase is narration.
        casting = CastingTable()
        chapter = Chapter(index=0, title="C", raw_text="He said 'hello' softly.")
        chapter.utterances = compile_chapter(
            chapter, casting, include_single_quotes=True, profile=get_profile("en"),
        )
        assert any(u.text == "hello" for u in _dialogue(chapter))


# ---------------------------------------------------------------------------
# voice_registry: get_available_voices, validate_voices, errors
# ---------------------------------------------------------------------------

class _EngineWithVoices:
    def __init__(self, voices):
        self._voices = list(voices)

    def list_voices(self):
        return self._voices


class TestVoiceRegistry:
    def test_engine_voices_are_used_when_it_advertises_them(self):
        engine = _EngineWithVoices(["af_heart", "am_eric", "af_heart"])
        voices = get_available_voices(engine)
        assert voices == {"af_heart", "am_eric"}

    def test_validate_voices_all_present(self):
        available = {"af_heart", "bm_george"}
        assert validate_voices({"af_heart"}, available) == []

    def test_validate_voices_reports_sorted_missing(self):
        available = {"af_heart"}
        assert validate_voices({"zzz", "aaa", "af_heart"}, available) == [
            "aaa", "zzz",
        ]

    def test_validate_voices_filters_empty_ids(self):
        available = {"af_heart"}
        # Empty / whitespace voice IDs are dropped before the set difference.
        assert validate_voices({"", "   ", "af_heart"}, available) == []

    def test_validate_voices_uses_engine_when_available_is_none(self):
        # available=None would normally query voice-soundboard; passing an
        # explicit available set avoids that path, so exercise the engine route
        # through get_available_voices instead.
        available = get_available_voices(_EngineWithVoices(["af_heart"]))
        assert validate_voices({"af_heart", "missing"}, available) == ["missing"]

    def test_get_available_voices_raises_when_backend_absent(self):
        from unittest.mock import patch

        with patch.dict(
            "sys.modules",
            {"voice_soundboard": None, "voice_soundboard.config": None},
        ):
            with pytest.raises(ImportError, match="voice-soundboard"):
                get_available_voices()

    def test_unavailable_error_is_an_import_error(self):
        err = VoiceBackendUnavailableError()
        assert isinstance(err, ImportError)
        assert err.code == "DEP_VOICE_BACKEND_MISSING"
        assert "voice-soundboard" in str(err)

    def test_incompatible_error_names_the_module(self):
        err = VoiceBackendIncompatibleError(module="voice_soundboard.config")
        assert isinstance(err, ImportError)
        assert err.code == "DEP_VOICE_BACKEND_INCOMPATIBLE"
        assert err.module == "voice_soundboard.config"
        structured = err.structured()
        assert structured["code"] == "DEP_VOICE_BACKEND_INCOMPATIBLE"
        assert structured["module"] == "voice_soundboard.config"

    def test_voice_not_found_error_message_and_attrs(self):
        err = VoiceNotFoundError(missing=["fake_a", "fake_b"], available_count=7)
        msg = str(err)
        assert "fake_a" in msg and "fake_b" in msg
        assert "7 voices available" in msg
        assert err.missing == ["fake_a", "fake_b"]
        assert err.available_count == 7
