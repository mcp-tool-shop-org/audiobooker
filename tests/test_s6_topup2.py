"""S6 top-up (round 2): fast, pure unit tests for still-uncovered branches.

Targets residual error/validation/edge lines in:
  - audiobooker.project
  - audiobooker.casting.presets
  - audiobooker.renderer.cache_manifest
  - audiobooker.casting.voice_suggester
  - audiobooker.nlp.normalizer
  - audiobooker.config_file

Everything runs in-memory / on tmp_path. No network, no real TTS, no ffmpeg.
Does NOT duplicate the scenarios already covered by test_s6_project.py,
test_s6_deep.py, test_s6_casting.py, test_s6_renderer.py.
"""

from __future__ import annotations

import builtins
import os
import sys
import types
from pathlib import Path

import pytest

from audiobooker.models import ProjectConfig
from audiobooker.project import AudiobookProject


def _book(text: str = "Hello world. More narration here.", **kw) -> AudiobookProject:
    return AudiobookProject.from_string(text, title="Book", author="Auth", **kw)


# ---------------------------------------------------------------------------
# project.py: CSV cell parsers (110-121)
# ---------------------------------------------------------------------------

class TestCsvParsers:
    def test_csv_float_unparseable_returns_default(self):
        from audiobooker.project import _csv_float

        assert _csv_float("not-a-number", 2.0) == 2.0
        assert _csv_float(None, 1.0) == 1.0
        assert _csv_float("   ", 3.0) == 3.0
        assert _csv_float("1.5", 0.0) == 1.5

    def test_csv_optional_float_blank_is_none(self):
        from audiobooker.project import _csv_optional_float

        assert _csv_optional_float("") is None
        assert _csv_optional_float(None) is None
        assert _csv_optional_float("bad") is None
        assert _csv_optional_float("0.5") == 0.5

    def test_csv_int_blank_returns_default(self):
        from audiobooker.project import _csv_int

        assert _csv_int("", 7) == 7
        assert _csv_int(None, 3) == 3

    def test_csv_int_unparseable_returns_default(self):
        from audiobooker.project import _csv_int

        assert _csv_int("abc", 9) == 9
        assert _csv_int("4", 0) == 4


# ---------------------------------------------------------------------------
# project.py: 3-way chapter payload merge (255-257)
# ---------------------------------------------------------------------------

class TestMergeChapterOurUttOnly:
    def test_our_utterance_match_copies_audio_defaults(self):
        from audiobooker.project import _merge_chapter_payloads

        base = [{"index": 0, "utterances": [{"text": "a"}]}]
        # ours changed utterances AND has audio; theirs unchanged utterances.
        ours = [{
            "index": 0,
            "utterances": [{"text": "a2"}],
            "audio_path": "out.wav",
        }]
        theirs = [{"index": 0, "utterances": [{"text": "a"}]}]
        merged = _merge_chapter_payloads(base, ours, theirs)
        assert merged[0]["audio_path"] == "out.wav"
        # duration_seconds absent in ours -> defaults to 0.0 (line 257)
        assert merged[0]["duration_seconds"] == 0.0


# ---------------------------------------------------------------------------
# project.py: _restore_render_state empty-state early return (569)
# ---------------------------------------------------------------------------

class TestRestoreRenderStateEmpty:
    def test_empty_state_is_noop(self):
        p = _book()
        before = p.progress.status
        p._restore_render_state({})
        assert p.progress.status == before


# ---------------------------------------------------------------------------
# project.py: _validate_kwargs rejects unknown fields (605)
# ---------------------------------------------------------------------------

class TestValidateKwargs:
    def test_unknown_kwarg_raises_typeerror(self):
        with pytest.raises(TypeError, match="Unknown project field"):
            AudiobookProject.from_string("hi.", title="T", not_a_field=1)


# ---------------------------------------------------------------------------
# project.py: factory FileNotFoundError paths (629, 760, 981-986)
# ---------------------------------------------------------------------------

class TestFactoryMissingSource:
    def test_from_epub_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="EPUB not found"):
            AudiobookProject.from_epub(tmp_path / "nope.epub")

    def test_from_pdf_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="PDF not found"):
            AudiobookProject.from_pdf(tmp_path / "nope.pdf")

    def test_from_text_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="Text file not found"):
            AudiobookProject.from_text(tmp_path / "nope.txt")

    def test_from_folder_missing_dir(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="Folder not found"):
            AudiobookProject.from_folder(tmp_path / "nope")


# ---------------------------------------------------------------------------
# project.py: from_folder happy path + empty-folder ValueError (924-965)
# ---------------------------------------------------------------------------

class TestFromFolder:
    def test_from_folder_builds_chapters(self, tmp_path):
        folder = tmp_path / "book"
        folder.mkdir()
        (folder / "01_intro.txt").write_text("Chapter one text here.", encoding="utf-8")
        (folder / "02_rising.txt").write_text("Chapter two text here.", encoding="utf-8")
        p = AudiobookProject.from_folder(folder)
        assert len(p.chapters) == 2
        assert p.title == "book"
        # narrator auto-cast
        assert "narrator" in p.casting.get_voice_mapping()

    def test_from_folder_empty_raises(self, tmp_path):
        folder = tmp_path / "empty"
        folder.mkdir()
        with pytest.raises((ValueError, FileNotFoundError)):
            AudiobookProject.from_folder(folder)

    def test_from_folder_title_author_override(self, tmp_path):
        folder = tmp_path / "book2"
        folder.mkdir()
        (folder / "c1.txt").write_text("Some text.", encoding="utf-8")
        p = AudiobookProject.from_folder(folder, title="Custom", author="Me")
        assert p.title == "Custom"
        assert p.author == "Me"


# ---------------------------------------------------------------------------
# project.py: from_pdf metadata + TypeError fallback (796-797, 875-879)
# ---------------------------------------------------------------------------

class TestFromPdfMonkeypatched:
    def test_from_pdf_metadata_and_signature_fallback(self, tmp_path, monkeypatch):
        import audiobooker.parser.pdf as pdf_mod

        pdf = tmp_path / "book.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        calls = {"n": 0}

        def fake_parse_pdf(path, **kwargs):
            # Modern signature (keep_titled_short_chapters/profile/force_text)
            # raises TypeError; the 2-arg force_text form raises too, so the
            # fallback chain reaches the minimal (min_chapter_words-only) call
            # at 796-797.
            calls["n"] += 1
            if "keep_titled_short_chapters" in kwargs or "profile" in kwargs:
                raise TypeError("unexpected keyword")
            if "force_text" in kwargs:
                raise TypeError("unexpected keyword force_text")
            meta = {"title": "PDF Title", "author": "PDF Author"}
            from audiobooker.models import Chapter

            return meta, [Chapter(index=0, title="One", raw_text="body text")]

        monkeypatch.setattr(pdf_mod, "parse_pdf", fake_parse_pdf)

        p = AudiobookProject.from_pdf(pdf)
        assert calls["n"] >= 3  # modern + force_text + minimal
        assert p.title == "PDF Title"
        assert p.author == "PDF Author"
        assert len(p.chapters) == 1


# ---------------------------------------------------------------------------
# project.py: _apply_override_to_compiled refuses cast names (1747-1753)
# ---------------------------------------------------------------------------

class TestApplyOverrideProtected:
    def test_protected_name_returns_empty_list(self):
        p = _book("Alice spoke softly to the room.")
        p.cast("Alice", "af_bella")
        p.compile()
        affected = p._apply_override_to_compiled("Alice", "A-liss")
        assert affected == []


# ---------------------------------------------------------------------------
# project.py: dry-run compile with user_emotion_rules (2863, 2895-2897)
#             and compile_chapter with user_emotion_rules (2985-2987)
# ---------------------------------------------------------------------------

class TestEmotionRulesPipeline:
    def _cfg(self):
        return ProjectConfig(
            emotion_mode="rule",
            user_emotion_rules={"grinned": "happy"},
        )

    def test_dry_run_merges_user_emotion_rules(self):
        p = AudiobookProject.from_string(
            'He grinned. "Wonderful," she said.',
            title="T",
            config=self._cfg(),
        )
        result = p.compile(dry_run=True)
        # dry-run returns a dict of {chapter_index: [utterances]}
        assert isinstance(result, dict)
        assert any(result.values())

    def test_compile_chapter_merges_user_emotion_rules(self):
        p = AudiobookProject.from_string(
            'He grinned at them all.',
            title="T",
            config=self._cfg(),
        )
        utts = p.compile_chapter(0)
        assert len(utts) >= 1


# ---------------------------------------------------------------------------
# project.py: render_chapter_to_audio index + flow (3313-3337), 3316 raise
# ---------------------------------------------------------------------------

class TestRenderChapterToAudio:
    def test_index_out_of_range_raises(self):
        p = _book()
        with pytest.raises(IndexError, match="out of range"):
            p.render_chapter(99)

    def test_negative_index_raises(self):
        p = _book()
        with pytest.raises(IndexError):
            p.render_chapter(-1)

    def test_render_chapter_uses_fake_engine(self, tmp_path, monkeypatch):
        import audiobooker.renderer.engine as eng_mod

        captured = {}

        def fake_render_chapter(chapter, casting, output_path):
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            Path(output_path).write_bytes(b"RIFF....WAVE")
            captured["out"] = Path(output_path)
            return Path(output_path)

        monkeypatch.setattr(eng_mod, "render_chapter", fake_render_chapter)

        p = _book("A short chapter to render.")
        out = p.render_chapter(0, output_path=tmp_path / "ch0.wav")
        assert out == tmp_path / "ch0.wav"
        assert out.exists()

    def test_render_chapter_default_output_dir(self, tmp_path, monkeypatch):
        import audiobooker.renderer.engine as eng_mod

        def fake_render_chapter(chapter, casting, output_path):
            Path(output_path).parent.mkdir(parents=True, exist_ok=True)
            Path(output_path).write_bytes(b"RIFF....WAVE")
            return Path(output_path)

        monkeypatch.setattr(eng_mod, "render_chapter", fake_render_chapter)
        monkeypatch.chdir(tmp_path)

        p = _book("Another short chapter.")
        out = p.render_chapter(0)  # no output_path -> _ensure_output_dir
        assert out.exists()
        assert out.name == "chapter_000.wav"


# ---------------------------------------------------------------------------
# project.py: _progress_with_persist callback (3261-3271)
# ---------------------------------------------------------------------------

class TestProgressWithPersist:
    def test_persist_on_rendered_status(self, tmp_path, monkeypatch):
        p = _book("Body.")
        p.project_path = str(tmp_path / "proj.audiobooker")
        saved = {"n": 0}
        monkeypatch.setattr(
            p, "save_render_progress", lambda: saved.__setitem__("n", saved["n"] + 1)
        )
        forwarded = []
        cb = p._progress_with_persist(lambda c, t, s="": forwarded.append((c, t, s)))
        cb(1, 3, "Rendered: chapter 1")
        cb(2, 3, "Cached: chapter 2")
        cb(3, 3, "")  # no status -> no persist, no forward-skip of persist
        assert saved["n"] == 2
        assert forwarded == [(1, 3, "Rendered: chapter 1"),
                             (2, 3, "Cached: chapter 2"),
                             (3, 3, "")]

    def test_no_project_path_skips_persist(self, tmp_path, monkeypatch):
        p = _book("Body.")
        p.project_path = None
        saved = {"n": 0}
        monkeypatch.setattr(
            p, "save_render_progress", lambda: saved.__setitem__("n", saved["n"] + 1)
        )
        cb = p._progress_with_persist(None)
        cb(1, 2, "Rendered: x")
        assert saved["n"] == 0


# ---------------------------------------------------------------------------
# casting/presets.py: _config_root platformdirs ImportError fallback (88-98)
# ---------------------------------------------------------------------------

class TestPresetConfigRoot:
    def test_fallback_without_platformdirs_windows_appdata(self, monkeypatch, tmp_path):
        from audiobooker.casting import presets

        real_import = builtins.__import__

        def no_platformdirs(name, *args, **kwargs):
            if name == "platformdirs":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        appdata = tmp_path / "AppData" / "Roaming"
        monkeypatch.setattr(builtins, "__import__", no_platformdirs)
        monkeypatch.setattr(
            presets, "os", types.SimpleNamespace(name="nt", environ={"APPDATA": str(appdata)})
        )
        root = presets._config_root()
        assert root == appdata / presets._APP_NAME

    def test_fallback_windows_no_appdata(self, monkeypatch, tmp_path):
        from audiobooker.casting import presets

        real_import = builtins.__import__

        def no_platformdirs(name, *args, **kwargs):
            if name == "platformdirs":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_platformdirs)
        monkeypatch.setattr(presets, "os", types.SimpleNamespace(name="nt", environ={}))
        monkeypatch.setattr(presets.Path, "home", staticmethod(lambda: tmp_path))
        root = presets._config_root()
        assert root == tmp_path / "AppData" / "Roaming" / presets._APP_NAME


# ---------------------------------------------------------------------------
# renderer/cache_manifest.py: UtteranceCacheEntry.is_valid edges (218-220)
# ---------------------------------------------------------------------------

class TestUtteranceCacheEntryValid:
    def test_stat_oserror_returns_false(self, tmp_path, monkeypatch):
        from audiobooker.renderer.cache_manifest import UtteranceCacheEntry

        wav = tmp_path / "u.wav"
        wav.write_bytes(b"data")
        entry = UtteranceCacheEntry(utterance_hash="h", wav_path=str(wav))

        import pathlib

        orig_stat = pathlib.Path.stat

        def boom(self, *a, **k):
            if str(self) == str(wav):
                raise OSError("stat failed")
            return orig_stat(self, *a, **k)

        monkeypatch.setattr(pathlib.Path, "stat", boom)
        assert entry.is_valid() is False

    def test_empty_wav_invalid(self, tmp_path):
        from audiobooker.renderer.cache_manifest import UtteranceCacheEntry

        wav = tmp_path / "empty.wav"
        wav.write_bytes(b"")
        entry = UtteranceCacheEntry(utterance_hash="h", wav_path=str(wav))
        assert entry.is_valid() is False

    def test_size_mismatch_invalid(self, tmp_path):
        from audiobooker.renderer.cache_manifest import UtteranceCacheEntry

        wav = tmp_path / "trunc.wav"
        wav.write_bytes(b"abc")
        entry = UtteranceCacheEntry(
            utterance_hash="h", wav_path=str(wav), size_bytes=999
        )
        assert entry.is_valid() is False

    def test_valid_entry(self, tmp_path):
        from audiobooker.renderer.cache_manifest import UtteranceCacheEntry

        wav = tmp_path / "ok.wav"
        wav.write_bytes(b"abc")
        entry = UtteranceCacheEntry(
            utterance_hash="h", wav_path=str(wav), size_bytes=3
        )
        assert entry.is_valid() is True

    def test_missing_wav_invalid(self, tmp_path):
        from audiobooker.renderer.cache_manifest import UtteranceCacheEntry

        entry = UtteranceCacheEntry(
            utterance_hash="h", wav_path=str(tmp_path / "gone.wav")
        )
        assert entry.is_valid() is False


# ---------------------------------------------------------------------------
# renderer/cache_manifest.py: save_utterance_manifest / save_manifest bak
# rename + recovery (345-354, 379-381, 426, 433-437)
# ---------------------------------------------------------------------------

class TestManifestSaveRecover:
    def test_save_utterance_manifest_rotates_bak(self, tmp_path):
        from audiobooker.renderer.cache_manifest import (
            UtteranceCacheManifest,
            save_utterance_manifest,
            load_utterance_manifest,
        )

        path = tmp_path / "render_v2_utterance.json"
        m = UtteranceCacheManifest(book_title="B")
        save_utterance_manifest(m, path)
        # leave a stale .bak so the next save must unlink it first (line 346)
        bak = path.with_suffix(".json.bak")
        bak.write_text("stale", encoding="utf-8")
        save_utterance_manifest(m, path)
        assert path.exists()
        assert not bak.exists()
        loaded = load_utterance_manifest(path)
        assert loaded is not None
        assert loaded.book_title == "B"

    def test_save_manifest_rotates_stale_bak(self, tmp_path):
        from audiobooker.renderer.cache_manifest import (
            CacheManifest,
            save_manifest,
        )

        path = tmp_path / "render_v2.json"
        m = CacheManifest(book_title="B")
        save_manifest(m, path)
        bak = path.with_suffix(".json.bak")
        bak.write_text("stale", encoding="utf-8")
        save_manifest(m, path)  # hits line 426 (bak.unlink)
        assert path.exists()
        assert not bak.exists()

    def test_load_manifest_recovers_from_bak(self, tmp_path):
        from audiobooker.renderer.cache_manifest import (
            CacheManifest,
            save_manifest,
            load_manifest,
        )

        path = tmp_path / "render_v2.json"
        m = CacheManifest(book_title="Recovered")
        save_manifest(m, path)
        # Simulate interrupted save: live gone, .bak present.
        bak = path.with_suffix(".json.bak")
        os.rename(str(path), str(bak))
        assert not path.exists()
        loaded = load_manifest(path)  # recovers (379)
        assert loaded is not None
        assert loaded.book_title == "Recovered"
        assert path.exists()

    def test_recover_bak_rename_oserror_returns_false(self, tmp_path, monkeypatch):
        from audiobooker.renderer import cache_manifest as cm

        path = tmp_path / "render_v2.json"
        bak = path.with_suffix(".json.bak")
        bak.write_text("{}", encoding="utf-8")

        def boom(src, dst):
            raise OSError("rename blocked")

        monkeypatch.setattr(cm.os, "rename", boom)
        assert cm._recover_live_from_bak(path) is False  # hits 379-381

    def test_load_manifest_no_file_no_bak_returns_none(self, tmp_path):
        from audiobooker.renderer.cache_manifest import load_manifest

        assert load_manifest(tmp_path / "missing.json") is None


# ---------------------------------------------------------------------------
# casting/voice_suggester.py: runtime metadata (205-215, 248-254)
# ---------------------------------------------------------------------------

class TestVoiceSuggesterRuntimeMetadata:
    def test_runtime_metadata_preferred(self, monkeypatch):
        from audiobooker.casting import voice_suggester as vs

        monkeypatch.setattr(vs, "_RUNTIME_METADATA_LOADED", False)
        monkeypatch.setattr(vs, "_RUNTIME_VOICE_METADATA", {})

        fake_pkg = types.ModuleType("voice_soundboard")
        fake_cfg = types.ModuleType("voice_soundboard.config")
        fake_cfg.VOICES = {
            "af_x": {
                "style": "warm",
                "tags": ["narration"],
                "gender": "female",
                "accent": "us",
            },
            "weird": "not-a-dict",
        }
        fake_pkg.config = fake_cfg
        monkeypatch.setitem(sys.modules, "voice_soundboard", fake_pkg)
        monkeypatch.setitem(sys.modules, "voice_soundboard.config", fake_cfg)

        info = vs._get_voice_info("af_x")
        assert info.gender == "female"
        assert info.accent == "us"
        assert info.style == "warm"
        assert info.tags == ["narration"]

    def test_runtime_metadata_import_error_falls_back(self, monkeypatch):
        from audiobooker.casting import voice_suggester as vs

        monkeypatch.setattr(vs, "_RUNTIME_METADATA_LOADED", False)
        monkeypatch.setattr(vs, "_RUNTIME_VOICE_METADATA", {})
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        # ImportError path -> curated notes fallback; no crash.
        vs._load_runtime_voice_metadata()
        assert vs._RUNTIME_VOICE_METADATA == {}


# ---------------------------------------------------------------------------
# casting/voice_suggester.py: empty gender cue pattern (326), style pref
# None continue (423), already-cast skip in bulk_assign (571)
# ---------------------------------------------------------------------------

class TestVoiceSuggesterBranches:
    def test_empty_cue_pattern_never_matches(self):
        from audiobooker.casting.voice_suggester import _build_gender_cue_pattern

        pat = _build_gender_cue_pattern(frozenset())
        assert pat.search("he she her his anything") is None

    def test_bulk_assign_skips_already_cast(self):
        from audiobooker.casting.voice_suggester import VoiceSuggester

        vs = VoiceSuggester()
        result = vs.bulk_assign(
            ["Alice", "Bob"],
            line_counts={"Alice": 5, "Bob": 5},
            already_cast={"Alice": "af_bella"},
        )
        # Alice keeps her pre-assigned voice (571 skip).
        assert result["Alice"] == "af_bella"
        assert "Bob" in result

    def test_suggest_for_speaker_returns_scored(self):
        from audiobooker.casting.voice_suggester import VoiceSuggester

        vs = VoiceSuggester()
        res = vs.suggest_for_speaker(
            "narrator", ["The quiet night fell."], is_narrator=True
        )
        assert res.speaker == "narrator"


# ---------------------------------------------------------------------------
# config_file.py: defensive OSError branches (337-338, 360-361, 369-370,
# 376-377, 385-386, 390-391)
# ---------------------------------------------------------------------------

class TestConfigFileDefensive:
    def test_read_toml_non_table_ignored(self, tmp_path, caplog):
        from audiobooker.config_file import _read_toml

        # A TOML document whose top level cannot be a bare scalar: write a
        # fragment that parses to a dict normally, so instead force the
        # not-a-dict branch via monkeypatch-free route: an array-only table is
        # still a dict, so simulate by patching the loader.
        import audiobooker.config_file as cf

        p = tmp_path / "x.toml"
        p.write_text("a = 1\n", encoding="utf-8")

        orig = cf._toml_load
        cf._toml_load = lambda f: [1, 2, 3]  # not a dict -> 337-338
        try:
            assert _read_toml(p) is None
        finally:
            cf._toml_load = orig
        assert "did not contain a TOML table" in caplog.text

    def test_find_project_rc_oserror_returns_none(self, tmp_path, monkeypatch):
        from audiobooker import config_file as cf

        def boom(self):
            raise OSError("is_file blew up")

        monkeypatch.setattr(Path, "is_file", boom)
        assert cf._find_project_rc(tmp_path) is None  # 360-361

    def test_find_pyproject_resolve_oserror(self, tmp_path, monkeypatch):
        from audiobooker import config_file as cf

        def boom(self):
            raise OSError("resolve blew up")

        monkeypatch.setattr(Path, "resolve", boom)
        assert cf._find_pyproject(tmp_path) is None  # 369-370

    def test_find_pyproject_is_file_oserror_continues(self, tmp_path, monkeypatch):
        from audiobooker import config_file as cf

        def boom(self):
            raise OSError("is_file blew up")

        monkeypatch.setattr(Path, "is_file", boom)
        # resolve works, but every candidate.is_file() raises -> 376-377 continue
        assert cf._find_pyproject(tmp_path) is None

    def test_user_rc_home_oserror_returns_none(self, monkeypatch):
        from audiobooker import config_file as cf

        def boom():
            raise RuntimeError("no home")

        monkeypatch.setattr(Path, "home", staticmethod(boom))
        assert cf._user_rc() is None  # 385-386

    def test_user_rc_is_file_oserror_returns_none(self, tmp_path, monkeypatch):
        from audiobooker import config_file as cf

        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))

        def boom(self):
            raise OSError("is_file blew up")

        monkeypatch.setattr(Path, "is_file", boom)
        assert cf._user_rc() is None  # 390-391


# ---------------------------------------------------------------------------
# nlp/normalizer.py: reachable ordinal / decade edges
# ---------------------------------------------------------------------------

class TestNormalizerEdges:
    def test_ordinal_tens_word_ieth(self):
        from audiobooker.nlp.normalizer import _int_to_ordinal

        # non-hyphen last word ending in 'y' -> 'ieth' (line 126)
        assert _int_to_ordinal(20) == "twentieth"
        assert _int_to_ordinal(40) == "fortieth"

    def test_ordinal_hyphenated_irregular(self):
        from audiobooker.nlp.normalizer import _int_to_ordinal

        assert _int_to_ordinal(21) == "twenty-first"
        assert _int_to_ordinal(23) == "twenty-third"

    def test_ordinal_zero_passthrough_in_text(self):
        from audiobooker.nlp.normalizer import normalize_numbers

        # "0th" -> n == 0 fails the (0, 9999] guard -> group kept (line 242)
        assert "0th" in normalize_numbers("the 0th item")

    def test_decade_hundreds(self):
        from audiobooker.nlp.normalizer import _decade_to_words

        assert _decade_to_words(1200) == "twelve hundreds"

    def test_decade_tens(self):
        from audiobooker.nlp.normalizer import _decade_to_words

        assert _decade_to_words(1960) == "nineteen sixties"

    def test_normalize_combined(self):
        from audiobooker.nlp.normalizer import normalize

        out = normalize("Dr. Smith paid $5 in the 1980s.")
        assert "Doctor" in out
        assert "dollars" in out
        assert "eighties" in out
