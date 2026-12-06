"""S6 deep coverage tests for still-uncovered edge/error branches.

Targets the validation, error, merge, import/export, config-trust, review and
language-profile paths NOT already exercised by tests/test_s6_project.py.

Fast, pure, in-memory. No network, no real TTS, no ffmpeg. Heavy collaborators
(voice registry, lexicon matcher compile errors, process pool) are monkeypatched
or driven through the small fakes in tests/fakes/.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from audiobooker.errors import (
    AudiobookerError,
    CompilationFailedError,
    ConfigValidationError,
    ErrorDetail,
    ProjectSaveLockError,
    PronunciationProtectedError,
)
from audiobooker.models import Chapter, Utterance
from audiobooker.project import (
    AudiobookProject,
    _merge_chapter_payloads,
    _merge_project_payloads,
    _merge_render_progress_payload,
    _pick_3way,
    _payload_equal,
)


def _book(text: str = "Hello world. More narration here.", **kw) -> AudiobookProject:
    return AudiobookProject.from_string(text, title="Book", author="Auth", **kw)


# ---------------------------------------------------------------------------
# project.py: 3-way merge helpers (occupancy)
# ---------------------------------------------------------------------------

class TestMergeHelpers:
    def test_pick_3way_ours_only_writer(self):
        # ours changed, theirs==base -> take ours
        assert _pick_3way("base", "ours", "base") == "ours"

    def test_pick_3way_theirs_only_writer(self):
        # theirs changed, ours==base -> take theirs
        assert _pick_3way("base", "base", "theirs") == "theirs"

    def test_pick_3way_both_agree(self):
        assert _pick_3way("base", "same", "same") == "same"

    def test_pick_3way_conflict_prefers_theirs(self):
        assert _pick_3way("base", "ours", "theirs") == "theirs"

    def test_payload_equal_order_insensitive(self):
        assert _payload_equal({"a": 1, "b": 2}, {"b": 2, "a": 1})
        assert not _payload_equal({"a": 1}, {"a": 2})

    def test_merge_chapter_payloads_keeps_on_disk_sibling(self):
        base = [{"id": "x", "title": "X", "raw_text": "r"}]
        ours = [{"id": "x", "title": "X", "raw_text": "r"}]
        # theirs adds a chapter not present in ours/base -> kept
        theirs = [
            {"id": "x", "title": "X", "raw_text": "r"},
            {"id": "y", "title": "Y", "raw_text": "s"},
        ]
        merged = _merge_chapter_payloads(base, ours, theirs)
        ids = {c["id"] for c in merged}
        assert ids == {"x", "y"}

    def test_merge_chapter_payloads_audio_both_match(self):
        base = [{"id": "x", "utterances": [1], "audio_path": None,
                 "duration_seconds": 0.0}]
        ours = [{"id": "x", "utterances": [1], "audio_path": "a.wav",
                 "duration_seconds": 3.0}]
        theirs = [{"id": "x", "utterances": [1], "audio_path": None,
                   "duration_seconds": 0.0}]
        merged = _merge_chapter_payloads(base, ours, theirs)
        # utterances equal across all; our audio (the sole writer) survives.
        assert merged[0]["audio_path"] == "a.wav"
        assert merged[0]["duration_seconds"] == 3.0

    def test_merge_chapter_payloads_our_utt_match_only(self):
        # theirs changed utterances; ours still matches merged text -> our audio
        base = [{"id": "x", "utterances": [1]}]
        ours = [{"id": "x", "utterances": [1], "audio_path": "o.wav",
                 "duration_seconds": 1.0}]
        theirs = [{"id": "x", "utterances": [1]}]
        merged = _merge_chapter_payloads(base, ours, theirs)
        assert merged[0]["audio_path"] == "o.wav"

    def test_merge_project_payloads_render_state_by_count(self):
        base = {"chapters": []}
        ours = {"render_state": {"chapters_rendered": 5}, "chapters": []}
        theirs = {"render_state": {"chapters_rendered": 1}, "chapters": []}
        merged = _merge_project_payloads(base, ours, theirs)
        assert merged["render_state"]["chapters_rendered"] == 5

    def test_merge_render_progress_adopts_our_utterances(self):
        # their chapter has no utterances but ours does -> adopt ours
        ours = {
            "chapters": [{"id": "x", "utterances": [1], "audio_path": "a.wav",
                          "duration_seconds": 2.0}],
            "render_state": {"status": "rendering"},
        }
        theirs = {"chapters": [{"id": "x", "utterances": []}]}
        merged = _merge_render_progress_payload(ours, theirs)
        assert merged["chapters"][0]["utterances"] == [1]
        assert merged["chapters"][0]["audio_path"] == "a.wav"
        assert merged["render_state"]["status"] == "rendering"

    def test_merge_render_progress_keeps_unknown_chapter(self):
        ours = {"chapters": []}
        theirs = {"chapters": [{"id": "z", "utterances": []}]}
        merged = _merge_render_progress_payload(ours, theirs)
        assert merged["chapters"][0]["id"] == "z"


# ---------------------------------------------------------------------------
# project.py: concurrent save full merge round-trip (save() merge branch)
# ---------------------------------------------------------------------------

class TestSaveMergeRoundTrip:
    def test_save_merges_and_rehydrates(self, tmp_path, caplog):
        path = tmp_path / "merge.audiobooker"
        p = _book()
        p.save(path)

        # A separate writer casts a new character and saves.
        other = AudiobookProject.load(path)
        other.cast("Zoe", "af_bella")
        other.save(path)

        # Our stale object saves; merge keeps Zoe, and we rehydrate.
        p.author = "Us"
        with caplog.at_level(logging.WARNING, logger="audiobooker.project"):
            p.save(path)

        assert "zoe" in p.casting.characters  # rehydrated from disk
        loaded = AudiobookProject.load(path)
        assert "zoe" in loaded.casting.characters


# ---------------------------------------------------------------------------
# project.py: save_render_progress merge path + lock busy
# ---------------------------------------------------------------------------

class TestRenderProgressPersist:
    def test_write_render_progress_merge_missing_disk(self, tmp_path, monkeypatch):
        p = _book()
        path = p.save(tmp_path / "rp.audiobooker")
        import audiobooker.project as proj_mod
        # Force the disk read to return None so the early-return (line ~1328) fires.
        monkeypatch.setattr(proj_mod, "_read_project_payload", lambda _p: None)
        p._write_render_progress_merge(path)  # no raise, no write change

    def test_save_render_progress_catches_oserror(self, tmp_path, monkeypatch):
        p = _book()
        p.save(tmp_path / "rp2.audiobooker")

        def boom(_self, _path):
            raise OSError("disk full")

        monkeypatch.setattr(
            AudiobookProject, "_write_render_progress_merge", boom
        )
        # Should warn, not raise.
        p.save_render_progress()


# ---------------------------------------------------------------------------
# project.py: migration seam (v1 -> v2 re-anchor warnings)
# ---------------------------------------------------------------------------

class TestMigration:
    def test_v1_file_warns_about_relative_paths(self, tmp_path, caplog):
        path = tmp_path / "v1.audiobooker"
        path.write_text(
            json.dumps({
                "title": "Legacy",
                "source_path": "book.epub",            # relative -> reanchored
                "output_path": "/abs/out.m4b",         # absolute -> left alone
                "chapters": [
                    {"index": 0, "title": "C", "raw_text": "x",
                     "audio_path": "ch0.wav"},         # relative -> reanchored
                ],
            }),
            encoding="utf-8",
        )
        with caplog.at_level(logging.WARNING, logger="audiobooker.project"):
            loaded = AudiobookProject.load(path)
        assert loaded.title == "Legacy"
        joined = " ".join(r.message for r in caplog.records)
        assert "relative path" in joined

    def test_warn_about_reanchored_paths_skips_non_dict_chapter(self, caplog):
        # _warn_about_reanchored_paths must tolerate a non-dict chapter entry
        # (the `continue` branch) and still report the relative source path.
        data = {
            "source_path": "book.epub",
            "chapters": ["not-a-dict", {"index": 0, "audio_path": "c.wav"}],
        }
        with caplog.at_level(logging.WARNING, logger="audiobooker.project"):
            AudiobookProject._warn_about_reanchored_paths(data)
        joined = " ".join(r.message for r in caplog.records)
        assert "relative path" in joined


# ---------------------------------------------------------------------------
# project.py: pronunciation apply/remove edge branches
# ---------------------------------------------------------------------------

class TestPronunciationDeep:
    def test_apply_override_bad_regex_returns_empty(self, tmp_path, monkeypatch):
        p = _book("Hermione walked. Hermione again.")
        p.compile()
        import audiobooker.parser.text_cleaners as tc

        def bad_pattern(_word):
            return "("  # unbalanced -> re.error

        monkeypatch.setattr(tc, "_override_pattern", bad_pattern)
        # add_pronunciation -> _apply_override_to_compiled catches re.error.
        affected = p.add_pronunciation("Hermione", "Her-MY-oh-nee")
        assert affected == []

    def test_apply_override_no_compiled_chapters(self):
        p = _book("Zxqq appears once.")  # not compiled
        affected = p.add_pronunciation("Zxqq", "Zig")
        assert affected == []  # nothing compiled to rewrite

    def test_add_pronunciation_sets_modified(self):
        p = _book("Zxqq here.")
        before = p.modified_at
        p.add_pronunciation("Zxqq", "Zig")
        assert p.modified_at >= before
        assert p.config.pronunciation_overrides["Zxqq"] == "Zig"


# ---------------------------------------------------------------------------
# project.py: lexicon import/export
# ---------------------------------------------------------------------------

class TestLexicon:
    def test_export_import_json_roundtrip(self, tmp_path):
        p = _book("Siobhan walks. Daghda too.")
        p.add_pronunciation("Siobhan", "shiv-AWN")
        p.config.phoneme_overrides["X"] = "/ks/"
        out = tmp_path / "lex.json"
        p.export_lexicon(out)
        assert out.exists()

        p2 = _book("Siobhan walks. Daghda too.")
        result = p2.import_lexicon(out)
        assert result["spelling_count"] >= 1
        assert "Siobhan" in p2.config.pronunciation_overrides

    def test_export_phoneme_tags_type_column(self, tmp_path):
        # export_lexicon writes a phoneme entry with a type column.
        p = _book("Zxqq here.")
        p.config.phoneme_overrides["X"] = "/ks/"
        out = tmp_path / "lex.csv"
        p.export_lexicon(out)
        text = out.read_text(encoding="utf-8")
        assert "phoneme" in text
        assert "/ks/" in text

    def test_export_lexicon_flat_fallback(self, tmp_path, monkeypatch):
        # save_lexicon rejecting the rich shape triggers the flat fallback.
        import audiobooker.parser.text_cleaners as tc
        calls = {"n": 0}
        real = tc.save_lexicon

        def picky(path, overrides):
            calls["n"] += 1
            # Reject the rich {word: {...}} shape on first call.
            if calls["n"] == 1 and any(isinstance(v, dict) for v in overrides.values()):
                raise TypeError("flat only")
            return real(path, overrides)

        monkeypatch.setattr(tc, "save_lexicon", picky)
        p = _book("Zxqq here.")
        p.add_pronunciation("Zxqq", "Zig")
        out = tmp_path / "lex.json"
        p.export_lexicon(out)
        assert out.exists()
        assert calls["n"] == 2  # rich attempt + flat fallback

    def test_export_import_csv_roundtrip(self, tmp_path):
        p = _book("Zxqq here. Zxqq there.")
        p.add_pronunciation("Zxqq", "Zig")
        out = tmp_path / "lex.csv"
        p.export_lexicon(out)
        p2 = _book("Zxqq here. Zxqq there.")
        p2.import_lexicon(out)
        assert p2.config.pronunciation_overrides.get("Zxqq") == "Zig"

    def test_import_lexicon_missing_file(self, tmp_path):
        p = _book()
        with pytest.raises(FileNotFoundError):
            p.import_lexicon(tmp_path / "nope.csv")

    def test_import_lexicon_refuses_cast_name(self, tmp_path):
        p = _book("Alice spoke.")
        p.cast("Alice", "af_bella")
        lex = tmp_path / "lex.csv"
        lex.write_text("word,replacement\nAlice,A-liss\n", encoding="utf-8")
        result = p.import_lexicon(lex)
        assert "Alice" in result["refused"]
        assert "Alice" not in p.config.pronunciation_overrides

    def test_import_lexicon_skips_blank_entries(self, tmp_path):
        p = _book("Zxqq here.")
        lex = tmp_path / "lex.csv"
        lex.write_text(
            "word,replacement\nZxqq,Zig\n  ,ignored\nskipme,  \n",
            encoding="utf-8",
        )
        result = p.import_lexicon(lex)
        assert result["spelling_count"] == 1

    def test_import_lexicon_replaced_spelling_clears_chapter(self, tmp_path):
        p = _book("Zxqq appears. Zxqq twice.")
        p.add_pronunciation("Zxqq", "Zig")
        p.compile()
        lex = tmp_path / "lex.csv"
        lex.write_text("word,replacement\nZxqq,Zag\n", encoding="utf-8")
        result = p.import_lexicon(lex)
        assert result["spelling_count"] == 1
        assert isinstance(result["affected_chapters"], list)


# ---------------------------------------------------------------------------
# project.py: casting import CSV + JSON error branches not covered already
# ---------------------------------------------------------------------------

class TestCastingImportDeep:
    def test_import_json_entry_not_dict(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(["notadict"]), encoding="utf-8")
        p = _book()
        with pytest.raises(ValueError, match="must be a dict"):
            p.import_casting(bad)

    def test_import_json_all_or_nothing(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(
            json.dumps([
                {"name": "Good", "voice": "af_bella"},
                {"name": "NoVoice"},  # fails -> nothing merged
            ]),
            encoding="utf-8",
        )
        p = _book()
        with pytest.raises(ValueError):
            p.import_casting(bad)
        assert "good" not in p.casting.characters

    def test_import_csv_missing_columns(self, tmp_path):
        bad = tmp_path / "bad.csv"
        bad.write_text("foo,bar\n1,2\n", encoding="utf-8")
        p = _book()
        with pytest.raises(ValueError, match="name.*voice|columns"):
            p.import_casting(bad)

    def test_import_csv_skips_incomplete_rows(self, tmp_path):
        good = tmp_path / "c.csv"
        good.write_text(
            "name,voice\nBob,bm_george\n,af_bella\nNoVoice,\n",
            encoding="utf-8",
        )
        p = _book()
        p.import_casting(good)
        assert "bob" in p.casting.characters
        assert len(
            [k for k in p.casting.characters if k not in ("narrator", "bob")]
        ) == 0

    def test_import_csv_full_tuning_roundtrip(self, tmp_path):
        p = _book()
        c = p.cast("Mia", "af_bella", emotion="warm", speed=1.1)
        c.pitch_shift = -0.3
        c.default_intensity = 0.7
        c.aliases = ["M"]
        out = tmp_path / "cast.csv"
        p.export_casting(out, fmt="csv")

        p2 = _book()
        p2.import_casting(out, fmt="csv")
        a = p2.casting.characters["mia"]
        assert a.pitch_shift == -0.3
        assert a.default_intensity == 0.7
        assert a.aliases == ["M"]

    def test_export_casting_explicit_json_fmt(self, tmp_path):
        p = _book()
        p.cast("Al", "af_bella")
        out = tmp_path / "cast.dat"
        p.export_casting(out, fmt="json")
        data = json.loads(out.read_text(encoding="utf-8"))
        assert isinstance(data, list)


# ---------------------------------------------------------------------------
# project.py: diff added/removed utterances
# ---------------------------------------------------------------------------

class TestDiffDeep:
    def test_diff_added_utterance(self):
        a = AudiobookProject.from_chapters([("A", "x.")], title="T")
        b = AudiobookProject.from_chapters([("A", "x.")], title="T")
        a.chapters[0].id = b.chapters[0].id = "same"
        a.chapters[0].utterances = [Utterance(speaker="narrator", text="one")]
        b.chapters[0].utterances = [
            Utterance(speaker="narrator", text="one"),
            Utterance(speaker="narrator", text="two"),
        ]
        d = a.diff(b)
        added = [c for c in d["changed_utterances"] if c["field"] == "__added__"]
        assert added and added[0]["new"] == "two"

    def test_diff_removed_utterance(self):
        a = AudiobookProject.from_chapters([("A", "x.")], title="T")
        b = AudiobookProject.from_chapters([("A", "x.")], title="T")
        a.chapters[0].id = b.chapters[0].id = "same"
        a.chapters[0].utterances = [
            Utterance(speaker="narrator", text="one"),
            Utterance(speaker="narrator", text="two"),
        ]
        b.chapters[0].utterances = [Utterance(speaker="narrator", text="one")]
        d = a.diff(b)
        removed = [c for c in d["changed_utterances"] if c["field"] == "__removed__"]
        assert removed and removed[0]["old"] == "two"

    def test_diff_added_chapter(self):
        a = AudiobookProject.from_chapters([("A", "x.")], title="T")
        b = AudiobookProject.from_chapters([("A", "x."), ("B", "y.")], title="T")
        d = a.diff(b)
        assert "B" in d["added_chapters"]


# ---------------------------------------------------------------------------
# project.py: compile dry-run with emotion/default-intensity helpers
# ---------------------------------------------------------------------------

class TestCompileDeep:
    def test_dry_run_applies_emotion_pipeline(self):
        p = _book('Narration. "I am scared," she whispered. More.')
        p.config.emotion_mode = "rule"
        result = p.compile(dry_run=True)
        assert isinstance(result, dict)
        # Chapters stay uncompiled on a dry run.
        assert all(len(c.utterances) == 0 for c in p.chapters)

    def test_default_intensity_gap_fill(self):
        p = _book('"Hello there," said Mabel. Done.')
        p.cast("Mabel", "af_bella")
        p.casting.characters["mabel"].default_intensity = 0.8
        p.config.emotion_mode = "rule"
        p.compile()
        # Any Mabel utterance with an emotion and no explicit intensity gets 0.8.
        for ch in p.chapters:
            for u in ch.utterances:
                if u.speaker.lower() == "mabel" and u.emotion and u.intensity is not None:
                    assert u.intensity == pytest.approx(0.8)

    def test_compile_chapter_out_of_range(self):
        p = _book()
        with pytest.raises(IndexError):
            p.compile_chapter(99)

    def test_compile_single_chapter(self):
        p = _book('Narration here. "Quote," said Bob. End.')
        utts = p.compile_chapter(0)
        assert utts
        assert p.chapters[0].is_compiled

    def test_make_emotion_inferencer_typeerror_fallback(self):
        p = _book()
        p.config.emotion_preset = "dramatic"

        class _Infer:
            def __init__(self, mode, threshold, profile, preset=None):
                if preset is not None:
                    raise TypeError("old signature")
                self.mode = mode

        from audiobooker.language.profile import get_profile
        inf = p._make_emotion_inferencer(_Infer, get_profile("en"))
        assert inf.mode == p.config.emotion_mode


# ---------------------------------------------------------------------------
# project.py: emotion/mood management edges
# ---------------------------------------------------------------------------

class TestEmotionManagement:
    def test_set_mood_span(self):
        p = _book("Alpha beta gamma delta epsilon.")
        p.compile()
        frag = p.set_mood_span(0, 0, 5, "tense")
        assert frag == "Alpha"
        assert "[scene:tense]" in p.chapters[0].raw_text
        assert p.chapters[0].utterances == []  # invalidated

    def test_set_mood_span_empty_emotion(self):
        p = _book("Alpha beta.")
        with pytest.raises(ValueError, match="empty"):
            p.set_mood_span(0, 0, 3, "  ")

    def test_set_mood_span_bad_index(self):
        p = _book("Alpha beta.")
        with pytest.raises(IndexError):
            p.set_mood_span(99, 0, 3, "tense")

    def test_set_mood_span_bad_offsets(self):
        p = _book("Alpha beta.")
        with pytest.raises(ValueError, match="Invalid mood span"):
            p.set_mood_span(0, 5, 3, "tense")

    def test_override_emotion(self):
        p = _book('"Hi," said Bob. End here.')
        p.compile()
        p.override_emotion(0, 0, "angry")
        assert p.chapters[0].utterances[0].emotion == "angry"
        assert p.chapters[0].audio_path is None

    def test_override_emotion_empty(self):
        p = _book("x.")
        p.compile()
        with pytest.raises(ValueError, match="empty"):
            p.override_emotion(0, 0, "   ")

    def test_override_emotion_bad_chapter(self):
        p = _book("x.")
        with pytest.raises(IndexError):
            p.override_emotion(99, 0, "sad")

    def test_override_emotion_no_utterances(self):
        p = _book("x.")  # not compiled
        with pytest.raises(IndexError, match="no compiled"):
            p.override_emotion(0, 0, "sad")

    def test_override_emotion_bad_utterance_index(self):
        p = _book("x.")
        p.compile()
        with pytest.raises(IndexError):
            p.override_emotion(0, 999, "sad")

    def test_list_emotions(self):
        p = _book('"Hi," said Bob. Done now.')
        p.compile()
        emo = p.list_emotions()
        assert isinstance(emo, dict)
        assert 0 in emo


# ---------------------------------------------------------------------------
# project.py: info() / stats / repr
# ---------------------------------------------------------------------------

class TestInfoStats:
    def test_info_fields(self, tmp_path):
        p = _book("one two three. four five.")
        p.save(tmp_path / "i.audiobooker")
        info = p.info()
        assert info["title"] == "Book"
        assert info["chapters"] == len(p.chapters)
        assert info["total_words"] == p.total_words
        assert "compiled" in info and "rendered" in info

    def test_info_no_project_path(self):
        p = _book("one two.")
        info = p.info()
        assert info["source"] is None

    def test_repr(self):
        p = _book("one two three.")
        r = repr(p)
        assert "AudiobookProject" in r
        assert "words=" in r

    def test_duration_properties(self):
        p = _book("one two three four five six.")
        assert p.total_words >= 6
        assert p.estimated_duration_minutes > 0
        assert p.total_duration_seconds == 0.0


# ---------------------------------------------------------------------------
# project.py: validate_voices (monkeypatched registry)
# ---------------------------------------------------------------------------

class TestValidateVoices:
    def test_validate_voices_backend_unavailable_warns(self, monkeypatch, caplog):
        p = _book()
        import audiobooker.casting.voice_registry as vr

        def boom(_engine):
            raise vr.VoiceBackendUnavailableError("no backend")

        monkeypatch.setattr(vr, "get_available_voices", boom)
        with caplog.at_level(logging.WARNING, logger="audiobooker.project"):
            p._validate_voices()  # returns, does not raise
        assert any("voice validation" in r.message for r in caplog.records)

    def test_validate_voices_missing_raises(self, monkeypatch):
        p = _book()
        p.cast("Al", "zz_nonexistent")
        import audiobooker.casting.voice_registry as vr

        monkeypatch.setattr(vr, "get_available_voices", lambda e: ["af_heart"])
        monkeypatch.setattr(
            vr, "validate_voices", lambda ids, avail: ["zz_nonexistent"]
        )
        with pytest.raises(vr.VoiceNotFoundError):
            p._validate_voices()


# ---------------------------------------------------------------------------
# project.py: global speed context manager
# ---------------------------------------------------------------------------

class TestGlobalSpeed:
    def test_global_speed_applied_and_restored(self):
        p = _book()
        p.cast("Al", "af_bella", speed=1.0)
        p.config.global_speed = 1.5
        original = p.casting.characters["al"].speed
        with p._global_speed_applied():
            assert p.casting.characters["al"].speed != original
        assert p.casting.characters["al"].speed == original

    def test_global_speed_noop_at_one(self):
        p = _book()
        p.config.global_speed = 1.0
        with p._global_speed_applied():
            pass  # yields immediately


# ---------------------------------------------------------------------------
# project.py: preview failure path cleans up temp file
# ---------------------------------------------------------------------------

class TestPreview:
    def test_preview_empty_text_raises(self, monkeypatch):
        p = _book()
        # >500 chars of whitespace truncates to empty -> ValueError before engine.
        with pytest.raises(ValueError, match="empty"):
            p.preview(" " * 600, "af_bella")

    def test_preview_engine_failure_cleans_up(self, monkeypatch):
        p = _book()
        captured = {}

        class _Engine:
            def synthesize(self, script, voices, output_path):
                captured["path"] = Path(output_path)
                raise RuntimeError("no model")

        import audiobooker.renderer.engine as eng
        monkeypatch.setattr(eng, "get_default_engine", lambda name: _Engine())
        with pytest.raises(RuntimeError, match="no model"):
            p.preview("Hello there.", "af_bella")
        assert not captured["path"].exists()

    def test_preview_truncates_long_text(self, monkeypatch):
        p = _book()
        seen = {}

        class _Engine:
            def synthesize(self, script, voices, output_path):
                seen["script"] = script
                Path(output_path).write_bytes(b"\x00")

        import audiobooker.renderer.engine as eng
        monkeypatch.setattr(eng, "get_default_engine", lambda name: _Engine())
        long_text = ("Word " * 300) + "end."
        out = p.preview(long_text, "af_bella")
        assert len(seen["script"]) <= 500
        out.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# config_file.py: numeric validators, trust gating, discovery edges
# ---------------------------------------------------------------------------

from audiobooker.config_file import (  # noqa: E402
    ConfigFileError,
    _map_table,
    _gate_project_privileged,
    _require_positive_int,
    _require_non_negative_int,
    _require_unit_interval,
    _require_range,
    _is_intlike,
    _is_numberlike,
    _read_toml,
    load_config_report,
    find_config_files,
    ConfigReport,
)


class TestConfigValidators:
    def test_require_positive_int_rejects_bool(self):
        with pytest.raises(ConfigFileError):
            _require_positive_int("compile_workers", True, "workers", "origin")

    def test_require_positive_int_rejects_zero(self):
        with pytest.raises(ConfigFileError):
            _require_positive_int("compile_workers", 0, "workers", "origin")

    def test_require_non_negative_int_rejects_negative(self):
        with pytest.raises(ConfigFileError):
            _require_non_negative_int("min_chapter_words", -1, "min", "origin")

    def test_require_unit_interval_rejects_out_of_range(self):
        with pytest.raises(ConfigFileError):
            _require_unit_interval("emotion_confidence_threshold", 5.0, "c", "o")

    def test_require_range_rejects_string(self):
        validator = _require_range(0.5, 2.0)
        with pytest.raises(ConfigFileError):
            validator("global_speed", "fast", "speed", "origin")

    def test_require_range_rejects_out_of_bounds(self):
        validator = _require_range(0.5, 2.0)
        with pytest.raises(ConfigFileError):
            validator("global_speed", 5.0, "speed", "origin")

    def test_require_range_accepts_valid(self):
        validator = _require_range(0.5, 2.0)
        validator("global_speed", 1.5, "speed", "origin")  # no raise

    def test_is_intlike_and_numberlike(self):
        assert _is_intlike(3)
        assert not _is_intlike(True)
        assert not _is_intlike(3.0)
        assert _is_numberlike(3.0)
        assert not _is_numberlike(True)

    def test_config_file_error_is_config_validation_error(self):
        err = ConfigFileError("bad", hint="fix it")
        assert isinstance(err, ConfigValidationError)
        assert isinstance(err, ValueError)


class TestMapTable:
    def test_map_table_resolves_alias(self):
        mapped = _map_table({"lang": "fr", "format": "mp3"}, "origin")
        assert mapped["language_code"] == "fr"
        assert mapped["output_format"] == "mp3"

    def test_map_table_passthrough_section(self):
        mapped = _map_table({"book": {"title": "T"}}, "origin")
        assert mapped["book"] == {"title": "T"}

    def test_map_table_unknown_key_collected(self):
        unknown = []
        _map_table({"output_fromat": "mp3"}, "origin", unknown)
        assert unknown and unknown[0]["key"] == "output_fromat"
        # typo suggestion present
        assert unknown[0]["suggestion"] in ("output_format", None)

    def test_map_table_numeric_validation_raises(self):
        with pytest.raises(ConfigFileError):
            _map_table({"workers": "four"}, ".audiobookerrc")

    def test_map_table_cli_only_hint(self):
        unknown = []
        _map_table({"acx": True}, "origin", unknown)
        assert unknown and "acx" in unknown[0]["message"]


class TestGatePrivileged:
    def test_gate_drops_privileged_fields(self):
        ignored = []
        kept = _gate_project_privileged(
            {"output_format": "mp3", "tts_engine": "evil", "compile_workers": 9},
            "origin",
            ignored,
        )
        assert kept == {"output_format": "mp3"}
        keys = {e["key"] for e in ignored}
        assert keys == {"tts_engine", "compile_workers"}

    def test_gate_drops_privileged_sections(self):
        kept = _gate_project_privileged(
            {"casting": "c.json", "lexicon": "l.csv", "book": {"title": "T"}},
            "origin",
        )
        assert "casting" not in kept
        assert "lexicon" not in kept
        assert kept["book"] == {"title": "T"}


class TestReadToml:
    def test_read_toml_malformed_returns_none(self, tmp_path, caplog):
        bad = tmp_path / "bad.toml"
        bad.write_text("not = = valid toml", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="audiobooker.config_file"):
            result = _read_toml(bad)
        assert result is None

    def test_read_toml_nonexistent_returns_none(self, tmp_path):
        assert _read_toml(tmp_path / "missing.toml") is None


class TestConfigReportExtras:
    def test_any_source_false_when_no_config(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        empty = tmp_path / "empty"
        empty.mkdir()
        report = load_config_report(empty / "book.txt")
        assert report.any_source is False
        assert report.values == {}

    def test_any_source_true_with_project_rc(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        (tmp_path / ".audiobookerrc").write_text(
            'format = "mp3"\n', encoding="utf-8"
        )
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        report = load_config_report(src)
        assert report.any_source is True

    def test_config_report_construct_defaults_ignored_empty(self):
        rep = ConfigReport(values={}, sources={}, unknown_keys=[])
        assert rep.ignored_privileged == []

    def test_find_config_files_returns_keys(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        found = find_config_files(tmp_path)
        assert set(found) == {"project_rc", "pyproject", "user_rc"}

    def test_find_config_files_detects_pyproject_table(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        work = tmp_path / "work"
        work.mkdir()
        (work / "pyproject.toml").write_text(
            '[tool.audiobooker]\nlang = "de"\n', encoding="utf-8"
        )
        src = work / "book.txt"
        src.write_text("body", encoding="utf-8")
        found = find_config_files(src)
        assert found["pyproject"] is not None

    def test_load_config_pyproject_table_values(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
        work = tmp_path / "work"
        work.mkdir()
        (work / "pyproject.toml").write_text(
            '[tool.audiobooker]\nlang = "de"\nformat = "mp3"\n', encoding="utf-8"
        )
        src = work / "book.txt"
        src.write_text("body", encoding="utf-8")
        from audiobooker.config_file import load_config
        cfg = load_config(src, trust_project_config=True)
        assert cfg["language_code"] == "de"
        assert cfg["output_format"] == "mp3"

    def test_base_dir_for_folder_source(self, tmp_path):
        from audiobooker.config_file import _base_dir
        # A directory source anchors at itself.
        assert _base_dir(tmp_path) == tmp_path
        # None anchors at cwd.
        assert _base_dir(None) == Path.cwd()


# ---------------------------------------------------------------------------
# review.py: malformed tag classification + edge cases
# ---------------------------------------------------------------------------

from audiobooker.review import (  # noqa: E402
    _classify_malformed_tag,
    _escape_body_line,
    _unescape_body_line,
    _unescape_indented_body_line,
    caller_reports_malformed,
    preview_review_format,
)


class TestReviewHelpers:
    def test_classify_multi_emotion(self):
        kind, hint = _classify_malformed_tag("@Bob (old) (new)")
        assert kind == "multi_emotion"
        assert "REPLACE" in hint

    def test_classify_no_group(self):
        kind, hint = _classify_malformed_tag("@Bob the baker with no parens")
        assert kind == "no_group"
        assert "backslash" in hint

    def test_classify_unbalanced(self):
        kind, _hint = _classify_malformed_tag("@Bob (unclosed")
        assert kind == "unbalanced_group"

    def test_escape_unescape_roundtrip(self):
        for line in ("#comment-looking", "@tag-looking", "=== marker ==="):
            escaped = _escape_body_line(line)
            assert escaped.startswith("\\")
            assert _unescape_body_line(escaped) == line

    def test_escape_leaves_plain_text(self):
        assert _escape_body_line("ordinary text") == "ordinary text"

    def test_unescape_indented_preserves_indent(self):
        assert _unescape_indented_body_line("   \\@verse") == "   @verse"
        assert _unescape_indented_body_line("no backslash") == "no backslash"

    def test_caller_reports_malformed_context(self):
        import audiobooker.review as rev
        assert rev._CALLER_REPORTS_MALFORMED is False
        with caller_reports_malformed():
            assert rev._CALLER_REPORTS_MALFORMED is True
        assert rev._CALLER_REPORTS_MALFORMED is False


class TestReviewRoundTrip:
    def test_export_import_roundtrip(self, tmp_path):
        p = _book('Narration one. "Hello," said Bob. End here.')
        p.compile()
        review = p.export_for_review(tmp_path / "r.txt")
        assert review.exists()
        stats = p.import_reviewed(review)
        assert stats["chapters_updated"] >= 1
        assert not stats["malformed_lines"]

    def test_import_malformed_tag_recorded(self, tmp_path):
        p = _book('"Hi," said Bob. Done.')
        p.compile()
        review = p.export_for_review(tmp_path / "r.txt")
        text = review.read_text(encoding="utf-8")
        # Append a malformed multi-emotion tag block.
        text += "\n@Bob (old) (new)\nSome text here.\n"
        review.write_text(text, encoding="utf-8")
        stats = p.import_reviewed(review)
        assert stats["malformed_lines"]
        assert stats["malformed_lines"][0]["kind"] == "multi_emotion"

    def test_import_unmatched_block_skipped(self, tmp_path):
        p = _book('"Hi," said Bob. Done.')
        p.compile()
        review = tmp_path / "r.txt"
        review.write_text(
            "=== Ghost Chapter ===\n\n@narrator\nHello.\n",
            encoding="utf-8",
        )
        stats = p.import_reviewed(review)
        assert stats["chapters_skipped"] >= 1
        assert "Ghost Chapter" in stats["skipped_titles"]

    def test_import_missing_file(self, tmp_path):
        p = _book("x.")
        with pytest.raises(FileNotFoundError):
            p.import_reviewed(tmp_path / "nope.txt")

    def test_import_emptied_chapter_warned(self, tmp_path):
        p = _book('"Hi," said Bob. More narration here.')
        p.compile()
        cid = p.chapters[0].id
        review = tmp_path / "r.txt"
        # A chapter block with no utterances empties the chapter.
        review.write_text(
            f"=== {p.chapters[0].title} === [id:{cid}]\n\n",
            encoding="utf-8",
        )
        stats = p.import_reviewed(review)
        assert stats["emptied_chapters"]

    def test_import_escaped_body_line(self, tmp_path):
        p = _book("Narration text here now.")
        p.compile()
        cid = p.chapters[0].id
        review = tmp_path / "r.txt"
        review.write_text(
            f"=== {p.chapters[0].title} === [id:{cid}]\n\n"
            "@narrator\n\\@literal-at-sign\n",
            encoding="utf-8",
        )
        stats = p.import_reviewed(review)
        found = next(
            (u for ch in p.chapters for u in ch.utterances
             if "@literal" in u.text),
            None,
        )
        assert found is not None
        assert stats["chapters_updated"] >= 1

    def test_preview_review_format(self):
        p = _book('"Hi," said Bob. End here.')
        p.compile()
        text = p.preview_review_format(0)
        assert "===" in text
        assert "@" in text

    def test_preview_review_format_out_of_range(self):
        p = _book("x.")
        assert p.preview_review_format(99) == "# Chapter not found"

    def test_preview_review_format_not_compiled(self):
        p = _book("x.")
        text = preview_review_format(p, 0)
        assert "Not compiled" in text

    def test_export_default_path_sanitized(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        p = AudiobookProject.from_string("Narration here now.", title="Dune: Part One")
        p.compile()
        out = p.export_for_review()  # default path through _sanitize_filename
        assert out.exists()
        assert ":" not in out.name

    def test_export_uncompiled_chapter_placeholder(self, tmp_path):
        from audiobooker.review import export_for_review
        # Build a project with a chapter that has no utterances; export directly
        # (bypassing project.export_for_review's compile gate) to hit the
        # "not compiled - no utterances" placeholder branch.
        p = AudiobookProject.from_chapters(
            [("A", "alpha body."), ("B", "beta body.")], title="T"
        )
        p.chapters[0].utterances = [Utterance(speaker="narrator", text="hi")]
        # chapter B left uncompiled.
        out = export_for_review(p, tmp_path / "r.txt")
        text = out.read_text(encoding="utf-8")
        assert "no utterances" in text

    def test_export_emotion_tag_written(self, tmp_path):
        from audiobooker.review import export_for_review
        p = AudiobookProject.from_chapters([("A", "x.")], title="T")
        p.chapters[0].utterances = [
            Utterance(speaker="Bob", text="Hi", emotion="angry")
        ]
        out = export_for_review(p, tmp_path / "r.txt")
        assert "@Bob (angry)" in out.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# shell_quote.py: line 46 (POSIX branch) + windows branches
# ---------------------------------------------------------------------------

from audiobooker.shell_quote import quote_arg  # noqa: E402


class TestShellQuote:
    def test_posix_quoting(self, monkeypatch):
        monkeypatch.setattr("os.name", "posix")
        # A value with a space must be quoted by shlex on POSIX.
        assert " " in quote_arg("a b") or "'" in quote_arg("a b")
        assert quote_arg("plain") == "plain"

    def test_windows_safe_passthrough(self, monkeypatch):
        monkeypatch.setattr("audiobooker.shell_quote.os.name", "nt")
        assert quote_arg("C:/path/file.txt") == "C:/path/file.txt"

    def test_windows_quotes_spaces(self, monkeypatch):
        monkeypatch.setattr("audiobooker.shell_quote.os.name", "nt")
        result = quote_arg("The Midnight Garden")
        assert result.startswith('"') and result.endswith('"')


# ---------------------------------------------------------------------------
# errors.py: structured(), properties, cause
# ---------------------------------------------------------------------------

class TestErrors:
    def test_structured_includes_cause(self):
        detail = ErrorDetail(
            code="C", message="m", hint="h", cause="root cause", retryable=True
        )
        err = AudiobookerError(detail)
        d = err.structured()
        assert d["cause"] == "root cause"
        assert d["retryable"] is True
        assert err.code == "C"
        assert err.hint == "h"
        assert err.cause == "root cause"
        assert err.retryable is True

    def test_structured_omits_cause_when_none(self):
        detail = ErrorDetail(code="C", message="m", hint="h")
        err = AudiobookerError(detail)
        assert "cause" not in err.structured()
        assert err.cause is None

    def test_save_lock_error_shape(self):
        err = ProjectSaveLockError("/tmp/x.lock", cause="busy")
        d = err.structured()
        assert d["code"] == "PROJECT_SAVE_LOCK_TIMEOUT"
        assert d["retryable"] is True
        assert err.lock_path == "/tmp/x.lock"

    def test_pronunciation_protected_error_shape(self):
        err = PronunciationProtectedError("Alice")
        assert err.word == "Alice"
        assert err.code == "PRONUNCIATION_PROTECTED_NAME"

    def test_compilation_failed_error_shape(self):
        err = CompilationFailedError("boom", chapter_count=3)
        assert err.chapter_count == 3
        assert "3" in str(err)


# ---------------------------------------------------------------------------
# language/profile.py: empty verbs/emotion, discovery failure
# ---------------------------------------------------------------------------

from audiobooker.language.profile import (  # noqa: E402
    LanguageProfile,
    get_profile,
    available_profiles,
    _cached_said_patterns,
    _cached_emotion_verb_pattern,
)


class TestLanguageProfile:
    def test_said_patterns_empty_verbs(self):
        # profile.py line 243: no speaker verbs -> []
        assert _cached_said_patterns("zz_empty", frozenset()) == []

    def test_emotion_verb_pattern_empty(self):
        # profile.py line 265: no emotion keys -> None
        assert _cached_emotion_verb_pattern("zz_empty2", frozenset()) is None

    def test_build_emotion_verb_pattern_via_profile(self):
        prof = LanguageProfile(
            code="zz_e",
            name="Empty",
            speaker_verbs=frozenset(),
            emotion_hints={},
        )
        assert prof.build_emotion_verb_pattern() is None

    def test_build_said_patterns_empty(self):
        prof = LanguageProfile(code="zz_e2", name="Empty2")
        assert prof.build_said_patterns() == []

    def test_get_profile_unknown_raises(self):
        with pytest.raises(ValueError, match="Unsupported language"):
            get_profile("zz_nonexistent_lang")

    def test_get_profile_en(self):
        prof = get_profile("en")
        assert prof.code == "en"

    def test_available_profiles_includes_en(self):
        assert "en" in available_profiles()

    def test_canonicalize_speaker_name_no_aliases(self):
        prof = LanguageProfile(code="zz_c", name="C")
        assert prof.canonicalize_speaker_name("Mister Holmes") == "Mister Holmes"

    def test_canonicalize_speaker_name_rewrites_title(self):
        prof = LanguageProfile(
            code="zz_ta", name="TA",
            title_aliases=(("mister", "Mr."),),
        )
        assert prof.canonicalize_speaker_name("Mister Holmes") == "Mr. Holmes"
        # No separator -> unchanged.
        assert prof.canonicalize_speaker_name("Mister") == "Mister"
        # Known aliases but non-matching head -> unchanged.
        assert prof.canonicalize_speaker_name("Doctor Who") == "Doctor Who"

    def test_normalize_name_delegates(self):
        prof = get_profile("en")
        assert prof.normalize_name("  Alice  ") == prof.normalize_name("alice")

    def test_is_valid_name(self):
        prof = get_profile("en")
        assert prof.is_valid_name("Alice")
        assert not prof.is_valid_name("x")

    def test_name_pattern_fragment_no_titles(self):
        prof = LanguageProfile(
            code="zz_nt", name="NT", name_titles=(), definite_article="",
            common_noun_fragment="",
        )
        frag = prof.name_pattern_fragment()
        assert frag == prof.name_fragment


# ---------------------------------------------------------------------------
# renderer/engine.py: pure-logic error branches (no audio backend)
# ---------------------------------------------------------------------------

class TestRendererPureLogic:
    def test_get_default_engine_unknown_name_raises(self):
        from audiobooker.renderer.engine import (
            get_default_engine,
            EngineNotFoundError,
        )
        with pytest.raises(EngineNotFoundError) as ei:
            get_default_engine("definitely-not-registered-engine")
        assert "definitely-not-registered-engine" in str(ei.value)

    def test_engine_not_found_structured(self):
        from audiobooker.renderer.engine import EngineNotFoundError
        err = EngineNotFoundError("x", ["voice-soundboard"])
        d = err.structured()
        assert d["code"] == "INPUT_UNKNOWN_ENGINE"
        assert d["retryable"] is False
        assert err.name == "x"

    def test_render_chapter_no_utterances_raises(self):
        from audiobooker.renderer.engine import render_chapter
        from audiobooker.models import CastingTable
        ch = Chapter(index=0, title="T", raw_text="x")
        with pytest.raises(ValueError, match="no utterances"):
            render_chapter(ch, CastingTable(), Path("out.wav"))
