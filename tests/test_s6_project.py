"""S6 coverage tests for audiobooker.project and audiobooker.models.

Fast, pure, in-memory. No network, no real TTS, no ffmpeg. Everything runs
through from_string / cast / compile and save/load round-trips to tmp_path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from audiobooker.errors import (
    CompilationFailedError,
    ConfigValidationError,
    PronunciationProtectedError,
    ProjectSaveLockError,
)
from audiobooker.models import (
    ATTRIBUTION_SOURCES,
    BookMetadata,
    CastingTable,
    Chapter,
    Character,
    ProjectConfig,
    UNSET,
    Utterance,
    UtteranceType,
    normalize_speaker_key,
    portable_path,
    resolve_stored_path,
)
from audiobooker.project import (
    AudiobookProject,
    RenderProgress,
    SCHEMA_VERSION,
    _coerce_schema_version,
    _sanitize_filename,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _book(text: str = "Hello world. More narration here.", **kw) -> AudiobookProject:
    return AudiobookProject.from_string(text, title="Book", author="Auth", **kw)


# ---------------------------------------------------------------------------
# Persistence: save / load round-trips
# ---------------------------------------------------------------------------

class TestPersistenceRoundTrip:
    def test_save_load_roundtrip_basic(self, tmp_path):
        p = _book()
        p.cast("Alice", "af_bella", emotion="warm")
        path = p.save(tmp_path / "proj.audiobooker")
        assert path.exists()

        loaded = AudiobookProject.load(path)
        assert loaded.title == "Book"
        assert loaded.author == "Auth"
        assert loaded.project_path == path
        assert "alice" in loaded.casting.characters
        assert loaded.casting.characters["alice"].voice == "af_bella"

    def test_save_writes_current_schema_version(self, tmp_path):
        p = _book()
        path = p.save(tmp_path / "p.audiobooker")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["schema_version"] == SCHEMA_VERSION

    def test_save_default_path_from_title(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        p = AudiobookProject(title="Bad/Name:Here")
        path = p.save()
        # Unsafe chars replaced with underscores by _sanitize_filename.
        assert path.name == "Bad_Name_Here.audiobooker"
        assert path.exists()

    def test_save_default_path_from_source(self, tmp_path):
        src = tmp_path / "novel.txt"
        src.write_text("A line.", encoding="utf-8")
        p = AudiobookProject(title="X", source_path=src)
        path = p.save()
        assert path.suffix == ".audiobooker"
        assert path.stem == "novel"
        path.unlink(missing_ok=True)

    def test_reopen_resumes_render_state(self, tmp_path):
        p = _book()
        p.progress.status = "rendering"
        p.progress.error_message = "half done"
        path = p.save(tmp_path / "r.audiobooker")

        loaded = AudiobookProject.load(path)
        assert loaded.progress.status == "rendering"
        assert loaded.progress.error_message == "half done"
        assert loaded.progress.total_chapters == len(loaded.chapters)

    def test_compiled_utterances_persist(self, tmp_path):
        p = _book('Narration. "Help me now," said Bob. The end.')
        p.compile()
        path = p.save(tmp_path / "c.audiobooker")
        loaded = AudiobookProject.load(path)
        assert sum(len(c.utterances) for c in loaded.chapters) > 0
        assert loaded.chapters[0].utterances[0].speaker

    def test_directory_already_exists_ok(self, tmp_path):
        d = tmp_path / "existing"
        d.mkdir()
        p = _book()
        path = p.save(d / "p.audiobooker")
        assert path.exists()


# ---------------------------------------------------------------------------
# Persistence: error handling
# ---------------------------------------------------------------------------

class TestPersistenceErrors:
    def test_load_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            AudiobookProject.load(tmp_path / "nope.audiobooker")

    def test_load_not_a_json_object(self, tmp_path):
        path = tmp_path / "arr.audiobooker"
        path.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(ValueError, match="JSON object"):
            AudiobookProject.load(path)

    def test_load_corrupt_json(self, tmp_path):
        path = tmp_path / "bad.audiobooker"
        path.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            AudiobookProject.load(path)

    def test_load_future_schema_rejected(self, tmp_path):
        path = tmp_path / "future.audiobooker"
        path.write_text(
            json.dumps({"schema_version": SCHEMA_VERSION + 1, "title": "Future"}),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="schema v"):
            AudiobookProject.load(path)

    def test_load_missing_schema_treated_as_v1_migrates(self, tmp_path):
        """A file with no schema_version is v1 and migrates to current."""
        path = tmp_path / "v1.audiobooker"
        path.write_text(
            json.dumps({"title": "Legacy", "author": "Old", "chapters": []}),
            encoding="utf-8",
        )
        loaded = AudiobookProject.load(path)
        assert loaded.title == "Legacy"

    def test_load_non_int_schema_version_rejected(self, tmp_path):
        path = tmp_path / "weird.audiobooker"
        path.write_text(
            json.dumps({"schema_version": "two", "title": "W"}), encoding="utf-8"
        )
        with pytest.raises(ValueError, match="schema"):
            AudiobookProject.load(path)

    def test_load_too_large_rejected(self, tmp_path, monkeypatch):
        path = tmp_path / "big.audiobooker"
        path.write_text("{}", encoding="utf-8")

        import audiobooker.project as proj_mod

        monkeypatch.setattr(proj_mod, "_MAX_PROJECT_FILE_BYTES", 1)
        with pytest.raises(ValueError, match="too large"):
            AudiobookProject.load(path)

    def test_coerce_schema_version_digit_string(self):
        assert _coerce_schema_version("2") == 2

    def test_coerce_schema_version_bool_rejected(self):
        with pytest.raises(ValueError):
            _coerce_schema_version(True)

    def test_coerce_schema_version_int_passthrough(self):
        assert _coerce_schema_version(1) == 1


# ---------------------------------------------------------------------------
# Persistence: occupancy / merge / lock
# ---------------------------------------------------------------------------

class TestOccupancy:
    def test_second_save_same_object_updates(self, tmp_path):
        p = _book()
        path = p.save(tmp_path / "o.audiobooker")
        first_mod = p.modified_at
        p.author = "Changed"
        p.save(path)
        loaded = AudiobookProject.load(path)
        assert loaded.author == "Changed"
        assert p.modified_at >= first_mod

    def test_concurrent_edit_merges_not_clobbers(self, tmp_path):
        """A concurrent on-disk casting edit survives a later save()."""
        path = tmp_path / "m.audiobooker"
        p = _book()
        p.save(path)

        # Simulate a separate process loading, casting, and saving.
        other = AudiobookProject.load(path)
        other.cast("Zoe", "af_bella")
        other.save(path)

        # Our stale object saves again; the merge should keep Zoe.
        p.author = "Us"
        p.save(path)

        loaded = AudiobookProject.load(path)
        assert "zoe" in loaded.casting.characters

    def test_save_lock_timeout_refuses(self, tmp_path):
        path = tmp_path / "locked.audiobooker"
        p = _book()
        p.save(path)
        lock = path.with_name(path.name + ".lock")
        lock.write_text("99999\n", encoding="utf-8")
        try:
            import audiobooker.project as proj_mod

            # Shrink the timeout so the test is fast.
            orig = proj_mod._SAVE_LOCK_TIMEOUT_S
            proj_mod._SAVE_LOCK_TIMEOUT_S = 0.1
            try:
                with pytest.raises(ProjectSaveLockError):
                    p.save(path)
            finally:
                proj_mod._SAVE_LOCK_TIMEOUT_S = orig
        finally:
            lock.unlink(missing_ok=True)

    def test_save_render_progress_no_path_is_noop(self):
        p = _book()
        assert p.project_path is None
        p.save_render_progress()  # should not raise

    def test_save_render_progress_missing_file_is_noop(self, tmp_path):
        p = _book()
        p.project_path = tmp_path / "ghost.audiobooker"
        p.save_render_progress()  # file doesn't exist -> no-op
        assert not (tmp_path / "ghost.audiobooker").exists()

    def test_save_render_progress_patches_existing(self, tmp_path):
        p = _book()
        path = p.save(tmp_path / "prog.audiobooker")
        p.progress.status = "rendering"
        p.save_render_progress()
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["render_state"]["status"] == "rendering"


# ---------------------------------------------------------------------------
# Portable path encoding (models)
# ---------------------------------------------------------------------------

class TestPortablePaths:
    def test_roundtrip_under_base(self, tmp_path):
        base = tmp_path
        target = tmp_path / "sub" / "a.wav"
        stored = portable_path(target, base)
        assert stored == "sub/a.wav"  # posix separators
        back = resolve_stored_path(stored, base)
        assert back == Path(target.resolve()) or back == target

    def test_none_roundtrip(self, tmp_path):
        assert portable_path(None, tmp_path) is None
        assert resolve_stored_path(None, tmp_path) is None

    def test_home_reduction(self):
        home = Path.home()
        stored = portable_path(home / "Music" / "b.m4b", base=None)
        assert stored.startswith("~")
        back = resolve_stored_path(stored, base=None)
        assert back == Path((home / "Music" / "b.m4b"))

    def test_rejects_traversal_on_load(self, tmp_path):
        with pytest.raises(ValueError, match="traversal"):
            resolve_stored_path("../escape.wav", tmp_path)

    def test_rejects_null_byte(self, tmp_path):
        with pytest.raises(ValueError, match="null byte"):
            resolve_stored_path("a\x00b.wav", tmp_path)


# ---------------------------------------------------------------------------
# cast / recast
# ---------------------------------------------------------------------------

class TestCasting:
    def test_cast_new_character_defaults(self):
        p = _book()
        c = p.cast("Alice", "af_bella")
        assert c.name == "Alice"
        assert c.voice == "af_bella"
        assert c.speed == 1.0
        assert c.emotion is None

    def test_recast_preserves_unmentioned_tuning(self):
        p = _book()
        p.cast("Alice", "af_bella", emotion="warm", speed=1.3)
        p.casting.characters["alice"].pitch_shift = -0.2
        p.casting.characters["alice"].aliases = ["Ali"]
        # Re-cast changing only the voice.
        c = p.cast("Alice", "bm_george")
        assert c.voice == "bm_george"
        assert c.emotion == "warm"  # preserved
        assert c.speed == 1.3  # preserved
        assert c.pitch_shift == -0.2  # preserved
        assert c.aliases == ["Ali"]  # preserved

    def test_recast_explicit_none_clears(self):
        p = _book()
        p.cast("Alice", "af_bella", emotion="warm")
        c = p.cast("Alice", "af_bella", emotion=None)
        assert c.emotion is None

    def test_cast_overwrites_voice(self):
        p = _book()
        p.cast("Alice", "af_bella")
        p.cast("Alice", "bm_george")
        assert len(p.casting.characters) == 2  # narrator + Alice (not 3)
        assert p.casting.characters["alice"].voice == "bm_george"

    def test_cast_invalid_speed_raises(self):
        p = _book()
        with pytest.raises(ValueError):
            p.cast("Alice", "af_bella", speed=5.0)

    def test_list_characters_and_detected(self):
        p = _book('"Hello there world," said Mabel. Done now.')
        p.compile()
        assert "narrator" in p.list_characters()
        assert "Mabel" in p.get_detected_speakers()

    def test_unknown_behavior_validated(self):
        with pytest.raises(ValueError, match="unknown_character_behavior"):
            CastingTable(unknown_character_behavior="bogus")

    def test_get_voice_fallbacks(self):
        t = CastingTable()
        t.cast("narrator", "af_heart")
        voice, emo = t.get_voice("Nobody")
        assert voice == "af_heart"  # falls back to narrator

    def test_get_voice_ask_returns_sentinel(self):
        t = CastingTable(unknown_character_behavior="ask")
        voice, _ = t.get_voice("Stranger")
        assert voice == CastingTable._UNCAST_VOICE

    def test_merge_speaker_folds_aliases(self):
        t = CastingTable()
        t.cast("narrator", "af_heart")
        t.cast("Dr. Merrin", "bm_george")
        t.cast("Merrin", "bm_george")
        t.characters["merrin"].line_count = 5
        merged = t.merge_speaker("Merrin", "Dr. Merrin")
        assert "merrin" not in t.characters
        assert "Merrin" in merged.aliases
        assert merged.line_count == 5

    def test_merge_speaker_into_self_raises(self):
        t = CastingTable()
        t.cast("Alice", "af_bella")
        with pytest.raises(ValueError, match="itself"):
            t.merge_speaker("Alice", "Alice")

    def test_merge_speaker_missing_source_raises(self):
        t = CastingTable()
        t.cast("Alice", "af_bella")
        with pytest.raises(ValueError, match="No cast member"):
            t.merge_speaker("Ghost", "Alice")

    def test_merge_speaker_refuses_narrator(self):
        t = CastingTable()
        t.cast("narrator", "af_heart")
        t.cast("Alice", "af_bella")
        with pytest.raises(ValueError, match="narrator"):
            t.merge_speaker("narrator", "Alice")

    def test_resolve_alias(self):
        t = CastingTable()
        c = t.cast("Alice", "af_bella")
        c.aliases = ["Ali"]
        assert t.resolve_alias("Ali") is c
        assert t.resolve_alias("Nobody") is None


# ---------------------------------------------------------------------------
# compile()
# ---------------------------------------------------------------------------

class TestCompile:
    def test_empty_project_compiles_clean(self):
        p = AudiobookProject(title="Empty")
        p.cast("narrator", "af_heart")
        assert p.compile() is None
        assert p.progress.status == "idle"

    def test_compile_populates_utterances(self):
        p = _book("Some narration. And more narration follows.")
        p.compile()
        assert p.chapters[0].is_compiled
        assert p.compile_summary["failed_chapters"] == []

    def test_dry_run_does_not_write(self):
        p = _book("Narration text here. And a bit more.")
        result = p.compile(dry_run=True)
        assert isinstance(result, dict)
        assert all(len(c.utterances) == 0 for c in p.chapters)

    def test_recompile_overwrites(self):
        p = _book("First body text here. More.")
        p.compile()
        first = len(p.chapters[0].utterances)
        p.compile()
        assert len(p.chapters[0].utterances) == first

    def test_skip_chapter_excluded_from_compile(self):
        p = AudiobookProject.from_chapters(
            [("Ch1", "Alpha body."), ("Ch2", "Beta body.")], title="T"
        )
        p.exclude_chapter(1)
        p.compile()
        assert p.chapters[0].is_compiled
        assert not p.chapters[1].is_compiled

    def test_progress_callback_invoked(self):
        p = _book("Body text one. Body text two.")
        calls = []
        p.compile(progress_callback=lambda c, t, title: calls.append((c, t, title)))
        assert calls
        assert calls[-1][1] == len(p.chapters)

    def test_all_chapters_fail_raises(self, monkeypatch):
        p = AudiobookProject.from_chapters([("Ch1", "text one.")], title="T")

        def boom(*a, **k):
            raise RuntimeError("compile exploded")

        import audiobooker.casting.dialogue as dial
        monkeypatch.setattr(dial, "compile_chapter", boom)
        with pytest.raises(CompilationFailedError):
            p.compile()
        assert p.progress.status == "error"

    def test_partial_failure_records_summary(self, monkeypatch):
        p = AudiobookProject.from_chapters(
            [("Ch1", "good text here."), ("Ch2", "also good.")], title="T"
        )

        import audiobooker.casting.dialogue as dial
        real = dial.compile_chapter

        def selective(chapter, casting, **k):
            if chapter.index == 1:
                raise RuntimeError("boom ch2")
            return real(chapter, casting, **k)

        monkeypatch.setattr(dial, "compile_chapter", selective)
        p.compile()
        assert p.progress.status == "error"
        failed = p.compile_summary["failed_chapters"]
        assert len(failed) == 1
        assert failed[0]["index"] == 1


# ---------------------------------------------------------------------------
# Chapter management (invalidation)
# ---------------------------------------------------------------------------

class TestChapterManagement:
    def _multi(self):
        return AudiobookProject.from_chapters(
            [("A", "one.\n\ntwo."), ("B", "three."), ("C", "four.")], title="T"
        )

    def test_exclude_include_bounds(self):
        p = self._multi()
        with pytest.raises(IndexError):
            p.exclude_chapter(99)
        p.exclude_chapter(0)
        assert p.chapters[0].skip is True
        p.include_chapter(0)
        assert p.chapters[0].skip is False

    def test_merge_chapters(self):
        p = self._multi()
        merged = p.merge_chapters(0, 1)
        assert merged.index == 0
        assert len(p.chapters) == 2
        assert "three." in merged.raw_text

    def test_merge_invalid_range(self):
        p = self._multi()
        with pytest.raises(ValueError):
            p.merge_chapters(1, 1)
        with pytest.raises(IndexError):
            p.merge_chapters(0, 99)

    def test_split_chapter(self):
        p = self._multi()
        first, second = p.split_chapter(0, 1)
        assert first.raw_text == "one."
        assert "two." in second.raw_text
        assert len(p.chapters) == 4

    def test_split_invalid_paragraph(self):
        p = self._multi()
        with pytest.raises(ValueError):
            p.split_chapter(0, 99)

    def test_rename_chapter(self):
        p = self._multi()
        p.chapters[0].audio_path = Path("fake.wav")
        c = p.rename_chapter(0, "New Title")
        assert c.title == "New Title"
        assert c.audio_path is None  # invalidated

    def test_rename_empty_raises(self):
        p = self._multi()
        with pytest.raises(ValueError):
            p.rename_chapter(0, "   ")

    def test_reorder_chapters(self):
        p = self._multi()
        p.reorder_chapters([2, 1, 0])
        assert [c.title for c in p.chapters] == ["C", "B", "A"]
        assert [c.index for c in p.chapters] == [0, 1, 2]

    def test_reorder_invalid_permutation(self):
        p = self._multi()
        with pytest.raises(ValueError):
            p.reorder_chapters([0, 0, 1])
        with pytest.raises(ValueError):
            p.reorder_chapters([0, 1])


# ---------------------------------------------------------------------------
# Pronunciation overrides
# ---------------------------------------------------------------------------

class TestPronunciation:
    def test_add_and_apply_to_compiled(self):
        p = _book("Hermione walked in. Hermione smiled.")
        p.compile()
        affected = p.add_pronunciation("Hermione", "Her-MY-oh-nee")
        assert 0 in affected
        assert "Her-MY-oh-nee" in p.chapters[0].utterances[0].text
        assert p.config.pronunciation_overrides["Hermione"] == "Her-MY-oh-nee"

    def test_add_empty_word_raises(self):
        p = _book()
        with pytest.raises(ValueError):
            p.add_pronunciation("  ", "x")

    def test_add_empty_replacement_raises(self):
        p = _book()
        with pytest.raises(ValueError):
            p.add_pronunciation("word", "   ")

    def test_add_protected_name_refused(self):
        p = _book()
        p.cast("Alice", "af_bella")
        with pytest.raises(PronunciationProtectedError):
            p.add_pronunciation("Alice", "A-liss")
        assert "Alice" not in p.config.pronunciation_overrides

    def test_remove_pronunciation(self):
        p = _book("Zxqq appears. Zxqq again.")
        p.compile()
        p.add_pronunciation("Zxqq", "Zig")
        affected = p.remove_pronunciation("Zxqq")
        assert 0 in affected
        assert "Zxqq" not in p.config.pronunciation_overrides
        # chapter cleared for recompile
        assert p.chapters[0].utterances == []

    def test_remove_unknown_raises(self):
        p = _book()
        with pytest.raises(KeyError):
            p.remove_pronunciation("never-added")


# ---------------------------------------------------------------------------
# Casting import/export
# ---------------------------------------------------------------------------

class TestCastingImportExport:
    def test_export_import_json_roundtrip(self, tmp_path):
        p = _book()
        c = p.cast("Alice", "af_bella", emotion="warm", speed=1.2)
        c.pitch_shift = -0.1
        c.default_intensity = 0.6
        out = tmp_path / "cast.json"
        p.export_casting(out)

        p2 = _book()
        p2.import_casting(out)
        a = p2.casting.characters["alice"]
        assert a.voice == "af_bella"
        assert a.pitch_shift == -0.1
        assert a.default_intensity == 0.6

    def test_export_import_csv_roundtrip(self, tmp_path):
        p = _book()
        p.cast("Bob", "bm_george", emotion="gruff", speed=0.9)
        out = tmp_path / "cast.csv"
        p.export_casting(out)
        assert out.read_text(encoding="utf-8").startswith("name,voice")

        p2 = _book()
        p2.import_casting(out)
        assert p2.casting.characters["bob"].voice == "bm_george"

    def test_import_missing_file(self, tmp_path):
        p = _book()
        with pytest.raises(FileNotFoundError):
            p.import_casting(tmp_path / "nope.json")

    def test_import_json_not_array(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text('{"not": "array"}', encoding="utf-8")
        p = _book()
        with pytest.raises(ValueError, match="JSON array"):
            p.import_casting(bad)

    def test_import_json_entry_missing_voice(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps([{"name": "NoVoice"}]), encoding="utf-8")
        p = _book()
        with pytest.raises(ValueError, match="name"):
            p.import_casting(bad)


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------

class TestDiff:
    def test_diff_added_and_removed(self):
        a = AudiobookProject.from_chapters([("A", "x."), ("B", "y.")], title="T")
        b = AudiobookProject.from_chapters([("A", "x.")], title="T")
        d = a.diff(b)
        assert "B" in d["removed_chapters"]
        assert d["added_chapters"] == []

    def test_diff_changed_utterance(self):
        a = AudiobookProject.from_chapters([("A", "x.")], title="T")
        b = AudiobookProject.from_chapters([("A", "x.")], title="T")
        a.chapters[0].utterances = [Utterance(speaker="narrator", text="hello")]
        b.chapters[0].utterances = [Utterance(speaker="narrator", text="goodbye")]
        d = a.diff(b)
        changed = [c for c in d["changed_utterances"] if c["field"] == "text"]
        assert changed and changed[0]["new"] == "goodbye"


# ---------------------------------------------------------------------------
# models: Utterance
# ---------------------------------------------------------------------------

class TestUtteranceModel:
    def test_to_from_dict_roundtrip(self):
        u = Utterance(
            speaker="Alice", text="Hi", utterance_type=UtteranceType.DIALOGUE,
            emotion="happy", intensity=0.5, attribution_source="tag",
            confidence=0.9,
        )
        d = u.to_dict()
        back = Utterance.from_dict(d)
        assert back.speaker == "Alice"
        assert back.intensity == 0.5
        assert back.attribution_source == "tag"
        assert back.confidence == 0.9

    def test_intensity_out_of_range(self):
        with pytest.raises(ValueError, match="intensity"):
            Utterance(speaker="a", text="b", intensity=2.0)

    def test_intensity_bool_rejected(self):
        with pytest.raises(ValueError, match="intensity"):
            Utterance(speaker="a", text="b", intensity=True)

    def test_bad_attribution_source(self):
        with pytest.raises(ValueError, match="attribution_source"):
            Utterance(speaker="a", text="b", attribution_source="bogus")

    def test_valid_attribution_sources(self):
        for src in ATTRIBUTION_SOURCES:
            Utterance(speaker="a", text="b", attribution_source=src, confidence=0.5)

    def test_confidence_out_of_range(self):
        with pytest.raises(ValueError, match="confidence"):
            Utterance(speaker="a", text="b", confidence=1.5)

    def test_confidence_bool_rejected(self):
        with pytest.raises(ValueError, match="confidence"):
            Utterance(speaker="a", text="b", confidence=False)

    def test_from_dict_missing_required_key(self):
        with pytest.raises(ValueError, match="missing required key"):
            Utterance.from_dict({"speaker": "a"})

    def test_to_dict_omits_unset_optional_fields(self):
        u = Utterance(speaker="a", text="b")
        d = u.to_dict()
        assert "intensity" not in d
        assert "attribution_source" not in d
        assert "confidence" not in d

    def test_to_script_line_with_hints(self):
        u = Utterance(speaker="Bob", text="Go", emotion="loud")
        line = u.to_script_line(speed=1.5, pitch_shift=0.3, emphasis=1.4)
        assert "[S1:Bob]" in line
        assert "(loud)" in line
        assert "{speed:1.5}" in line
        assert "{pitch:0.3}" in line
        assert "{emphasis:1.4}" in line


# ---------------------------------------------------------------------------
# models: Chapter
# ---------------------------------------------------------------------------

class TestChapterModel:
    def test_auto_id_generated(self):
        c = Chapter(index=0, title="T", raw_text="x")
        assert c.id  # non-empty hash

    def test_word_count_and_duration(self):
        c = Chapter(index=0, title="T", raw_text="one two three")
        assert c.word_count == 3
        assert c.estimated_duration_minutes == pytest.approx(3 / 150)

    def test_is_compiled_and_rendered(self, tmp_path):
        c = Chapter(index=0, title="T", raw_text="x")
        assert not c.is_compiled
        assert not c.is_rendered
        c.utterances = [Utterance(speaker="narrator", text="hi")]
        assert c.is_compiled
        wav = tmp_path / "ch.wav"
        wav.write_bytes(b"\x00")
        c.audio_path = wav
        assert c.is_rendered

    def test_to_from_dict_roundtrip(self, tmp_path):
        c = Chapter(index=2, title="Two", raw_text="body", skip=True,
                    pause_before_ms=100, pause_after_ms=200)
        c.utterances = [Utterance(speaker="narrator", text="hi")]
        d = c.to_dict(base=tmp_path)
        back = Chapter.from_dict(d, base=tmp_path)
        assert back.index == 2
        assert back.skip is True
        assert back.pause_before_ms == 100
        assert len(back.utterances) == 1

    def test_from_dict_missing_required_key(self):
        with pytest.raises(ValueError, match="missing required key"):
            Chapter.from_dict({"index": 0, "title": "T"})


# ---------------------------------------------------------------------------
# models: Character
# ---------------------------------------------------------------------------

class TestCharacterModel:
    def test_roundtrip_with_intensity(self):
        c = Character(name="A", voice="af_bella", default_intensity=0.7)
        back = Character.from_dict(c.to_dict())
        assert back.default_intensity == 0.7

    def test_default_intensity_out_of_range(self):
        with pytest.raises(ValueError, match="default_intensity"):
            Character(name="A", voice="v", default_intensity=1.5)

    def test_speed_out_of_range(self):
        with pytest.raises(ValueError, match="speed"):
            Character(name="A", voice="v", speed=3.0)

    def test_pitch_out_of_range(self):
        with pytest.raises(ValueError, match="pitch_shift"):
            Character(name="A", voice="v", pitch_shift=2.0)

    def test_emphasis_out_of_range(self):
        with pytest.raises(ValueError, match="emphasis"):
            Character(name="A", voice="v", emphasis=5.0)

    def test_from_dict_missing_required_key(self):
        with pytest.raises(ValueError, match="missing required key"):
            Character.from_dict({"name": "A"})

    def test_to_dict_omits_unset_intensity(self):
        c = Character(name="A", voice="v")
        assert "default_intensity" not in c.to_dict()


# ---------------------------------------------------------------------------
# models: CastingTable serialization
# ---------------------------------------------------------------------------

class TestCastingTableModel:
    def test_to_from_dict_roundtrip(self):
        t = CastingTable(default_narrator="narrator", fallback_voice_id="af_heart")
        t.cast("Alice", "af_bella")
        back = CastingTable.from_dict(t.to_dict())
        assert "alice" in back.characters
        assert back.fallback_voice_id == "af_heart"

    def test_from_dict_renormalizes_keys(self):
        # Key stored in a non-normalized spelling (uppercase) gets re-keyed.
        data = {
            "characters": {"ALICE": {"name": "Alice", "voice": "af_bella"}},
            "default_narrator": "narrator",
            "unknown_character_behavior": "narrator",
            "fallback_voice_id": "af_heart",
        }
        t = CastingTable.from_dict(data)
        assert "alice" in t.characters

    def test_get_speed_and_voice_mapping(self):
        t = CastingTable()
        t.cast("Alice", "af_bella", speed=1.4)
        assert t.get_speed("Alice") == 1.4
        assert t.get_speed("Unknown") == 1.0
        assert t.get_voice_mapping()["alice"] == "af_bella"

    def test_protected_names(self):
        t = CastingTable()
        t.cast("narrator", "af_heart")
        c = t.cast("Alice", "af_bella")
        c.aliases = ["Ali"]
        names = t.protected_names()
        assert "alice" in names
        assert "ali" in names
        assert "narrator" in names

    def test_get_uncast_at_render(self):
        t = CastingTable(unknown_character_behavior="ask")
        t.cast("narrator", "af_heart")
        utts = [
            Utterance(speaker="narrator", text="x"),
            Utterance(speaker="Ghost", text="y"),
        ]
        assert t.get_uncast_at_render(utts) == ["Ghost"]


# ---------------------------------------------------------------------------
# models: ProjectConfig
# ---------------------------------------------------------------------------

class TestProjectConfigModel:
    def test_to_from_dict_roundtrip(self):
        cfg = ProjectConfig(sample_rate=44100, global_speed=1.5,
                            emotion_preset="dramatic", utterance_cache=True)
        back = ProjectConfig.from_dict(cfg.to_dict())
        assert back.sample_rate == 44100
        assert back.global_speed == 1.5
        assert back.emotion_preset == "dramatic"
        assert back.utterance_cache is True

    def test_invalid_output_format(self):
        with pytest.raises(ValueError, match="output_format"):
            ProjectConfig(output_format="xyz")

    def test_invalid_booknlp_mode(self):
        with pytest.raises(ValueError, match="booknlp_mode"):
            ProjectConfig(booknlp_mode="maybe")

    def test_invalid_emotion_mode(self):
        with pytest.raises(ValueError, match="emotion_mode"):
            ProjectConfig(emotion_mode="loud")

    def test_invalid_footnote_behavior(self):
        with pytest.raises(ValueError, match="footnote_behavior"):
            ProjectConfig(footnote_behavior="drop")

    def test_invalid_global_speed(self):
        with pytest.raises(ValueError, match="global_speed"):
            ProjectConfig(global_speed=5.0)

    def test_invalid_output_profile(self):
        with pytest.raises(ValueError, match="output_profile"):
            ProjectConfig(output_profile="hifi")

    def test_invalid_use_toc(self):
        with pytest.raises(ValueError, match="use_toc"):
            ProjectConfig(use_toc="sometimes")

    def test_invalid_emotion_preset(self):
        with pytest.raises(ValueError, match="emotion_preset"):
            ProjectConfig(emotion_preset="spicy")

    def test_bad_sample_rate_is_config_validation_error(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(sample_rate=-1)

    def test_bad_compile_workers(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(compile_workers="four")

    def test_bad_confidence_threshold(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(emotion_confidence_threshold=5.0)

    def test_bad_bool_field(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(clean_text="yes")

    def test_bad_str_dict(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(pronunciation_overrides={"a": 1})

    def test_empty_language_code(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(language_code="")

    def test_bad_optional_bitrate(self):
        with pytest.raises(ConfigValidationError):
            ProjectConfig(aac_bitrate=192)

    def test_effective_speed_clamps(self):
        cfg = ProjectConfig(global_speed=2.0)
        assert cfg.effective_speed(2.0) == 2.0  # clamped to max
        assert cfg.effective_speed(1.0) == 2.0
        cfg2 = ProjectConfig(global_speed=0.5)
        assert cfg2.effective_speed(0.5) == 0.5  # clamped to min

    def test_effective_speed_bad_input_falls_back(self):
        cfg = ProjectConfig(global_speed=1.5)
        # non-numeric character speed -> falls back to global_speed clamped
        assert cfg.effective_speed("fast") == 1.5


# ---------------------------------------------------------------------------
# models: BookMetadata
# ---------------------------------------------------------------------------

class TestBookMetadataModel:
    def test_to_from_dict_roundtrip(self, tmp_path):
        cover = tmp_path / "cover.jpg"
        cover.write_bytes(b"\x00")
        m = BookMetadata(cover_art_path=cover, genre="SciFi", series="S",
                        series_index=2, year=2020, publisher="Pub")
        d = m.to_dict(base=tmp_path)
        back = BookMetadata.from_dict(d, base=tmp_path)
        assert back.genre == "SciFi"
        assert back.series_index == 2
        assert back.year == 2020

    def test_empty_metadata_roundtrip(self):
        m = BookMetadata()
        back = BookMetadata.from_dict(m.to_dict())
        assert back.cover_art_path is None
        assert back.genre == ""


# ---------------------------------------------------------------------------
# models: free helpers
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_normalize_speaker_key_idempotent(self):
        once = normalize_speaker_key("  José  ")
        twice = normalize_speaker_key(once)
        assert once == twice
        assert normalize_speaker_key("") == ""

    def test_normalize_strips_invisible(self):
        assert normalize_speaker_key("Ma​ria") == normalize_speaker_key("Maria")

    def test_sanitize_filename(self):
        assert _sanitize_filename('a/b:c*d') == "a_b_c_d"
        assert _sanitize_filename("") == "untitled"

    def test_unset_repr(self):
        assert repr(UNSET) == "<unset>"

    def test_render_progress_defaults(self):
        rp = RenderProgress()
        assert rp.status == "idle"
        assert rp.current_chapter == 0
