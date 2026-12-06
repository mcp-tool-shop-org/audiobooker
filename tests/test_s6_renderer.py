"""
S6 renderer-layer unit tests — LOGIC/ERROR paths only.

Hermetic: no real TTS (voice-soundboard), no FFmpeg, no numpy/soundfile, no
network. Targets pure-python logic in the renderer package: cache manifests,
hashing, progress tracking, failure reports, protocol normalization, ffmpeg
runner error branches, and the pure-logic/guard branches of engine.py and
output.py that are reachable without audio backends.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from audiobooker.models import (
    CastingTable,
    Chapter,
    ProjectConfig,
    Utterance,
    UtteranceType,
)
from audiobooker.renderer import cache_manifest as cm
from audiobooker.renderer import hash_utils as hu
from audiobooker.renderer.progress import RenderProgressTracker
from audiobooker.renderer.failure_report import RenderFailureReport
from audiobooker.renderer.protocols import RunResult, SynthesisResult


# ---------------------------------------------------------------------------
# cache_manifest.py
# ---------------------------------------------------------------------------

def _entry(index=0, status="ok", wav_path="x.wav", **kw) -> cm.ChapterCacheEntry:
    return cm.ChapterCacheEntry(
        chapter_index=index,
        text_hash=kw.get("text_hash", "t"),
        casting_hash=kw.get("casting_hash", "c"),
        render_params_hash=kw.get("render_params_hash", "r"),
        wav_path=wav_path,
        status=status,
        duration_s=kw.get("duration_s", 0.0),
        size_bytes=kw.get("size_bytes", 0),
    )


class TestCacheManifestRoundTrip:
    def test_create_save_load_round_trip(self, tmp_path: Path):
        manifest = cm.CacheManifest(book_title="Book", config_hash="cfg")
        manifest.set_entry(_entry(0, wav_path=str(tmp_path / "c0.wav")))
        manifest.set_entry(_entry(1, wav_path=str(tmp_path / "c1.wav")))

        mpath = tmp_path / "m" / cm.MANIFEST_FILENAME
        cm.save_manifest(manifest, mpath)
        assert mpath.exists()
        assert manifest.last_updated  # stamped on save

        loaded = cm.load_manifest(mpath)
        assert loaded is not None
        assert loaded.book_title == "Book"
        assert loaded.config_hash == "cfg"
        assert len(loaded.chapters) == 2
        # Index rebuilt via __post_init__/from_dict
        assert loaded.get_entry(1) is not None
        assert loaded.get_entry(1).chapter_index == 1

    def test_to_dict_drops_private_index(self):
        manifest = cm.CacheManifest()
        manifest.set_entry(_entry(0))
        d = manifest.to_dict()
        assert "_index" not in d
        assert d["chapters"][0]["chapter_index"] == 0

    def test_set_entry_replaces_existing(self):
        manifest = cm.CacheManifest()
        manifest.set_entry(_entry(0, duration_s=1.0))
        manifest.set_entry(_entry(0, duration_s=9.0))
        assert len(manifest.chapters) == 1
        assert manifest.get_entry(0).duration_s == 9.0

    def test_get_entry_missing_returns_none(self):
        manifest = cm.CacheManifest()
        assert manifest.get_entry(42) is None

    def test_ok_and_failed_filters(self):
        manifest = cm.CacheManifest()
        manifest.set_entry(_entry(0, status="ok"))
        manifest.set_entry(_entry(1, status="failed"))
        manifest.set_entry(_entry(2, status="pending"))
        assert [e.chapter_index for e in manifest.ok_chapters()] == [0]
        assert [e.chapter_index for e in manifest.failed_chapters()] == [1]


class TestLoadManifestErrors:
    def test_missing_file_returns_none(self, tmp_path: Path):
        assert cm.load_manifest(tmp_path / "nope.json") is None

    def test_corrupt_json_returns_none(self, tmp_path: Path):
        p = tmp_path / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        assert cm.load_manifest(p) is None

    def test_future_version_ignored(self, tmp_path: Path):
        p = tmp_path / "future.json"
        p.write_text(
            json.dumps({"version": cm.MANIFEST_VERSION + 1, "chapters": []}),
            encoding="utf-8",
        )
        assert cm.load_manifest(p) is None

    def test_recover_from_bak_when_live_missing(self, tmp_path: Path):
        """Interrupted-save shape: only <name>.json.bak exists."""
        mpath = tmp_path / cm.MANIFEST_FILENAME
        bak = mpath.with_suffix(".json.bak")
        manifest = cm.CacheManifest(book_title="Recovered")
        bak.write_text(manifest.to_json(), encoding="utf-8")

        loaded = cm.load_manifest(mpath)
        assert loaded is not None
        assert loaded.book_title == "Recovered"
        # Live file was recovered from the .bak
        assert mpath.exists()

    def test_save_removes_bak_on_success(self, tmp_path: Path):
        mpath = tmp_path / cm.MANIFEST_FILENAME
        manifest = cm.CacheManifest()
        cm.save_manifest(manifest, mpath)  # first write, no existing
        manifest.set_entry(_entry(0))
        cm.save_manifest(manifest, mpath)  # second write moves live->bak->remove
        assert not mpath.with_suffix(".json.bak").exists()


class TestChapterCacheEntryIsValid:
    def test_valid_when_hashes_match_and_file_present(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav))
        assert e.is_valid("t", "c", "r") is True

    def test_invalid_when_not_ok(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav), status="pending")
        assert e.is_valid("t", "c", "r") is False

    def test_invalid_on_text_hash_mismatch(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav))
        assert e.is_valid("DIFFERENT", "c", "r") is False

    def test_invalid_on_casting_hash_mismatch(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav))
        assert e.is_valid("t", "DIFFERENT", "r") is False

    def test_invalid_on_params_hash_mismatch(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav))
        assert e.is_valid("t", "c", "DIFFERENT") is False

    def test_invalid_when_wav_missing(self, tmp_path: Path):
        e = _entry(0, wav_path=str(tmp_path / "gone.wav"))
        assert e.is_valid("t", "c", "r") is False

    def test_invalid_when_wav_empty(self, tmp_path: Path):
        wav = tmp_path / "empty.wav"
        wav.write_bytes(b"")
        e = _entry(0, wav_path=str(wav))
        assert e.is_valid("t", "c", "r") is False

    def test_invalid_when_size_differs_from_recorded(self, tmp_path: Path):
        wav = tmp_path / "trunc.wav"
        wav.write_bytes(b"abc")  # 3 bytes
        e = _entry(0, wav_path=str(wav), size_bytes=99)
        assert e.is_valid("t", "c", "r") is False

    def test_valid_when_size_matches_recorded(self, tmp_path: Path):
        wav = tmp_path / "ok.wav"
        wav.write_bytes(b"abcde")
        e = _entry(0, wav_path=str(wav), size_bytes=5)
        assert e.is_valid("t", "c", "r") is True

    def test_oserror_on_stat_is_not_valid(self, tmp_path: Path):
        wav = tmp_path / "c.wav"
        wav.write_bytes(b"abc")
        e = _entry(0, wav_path=str(wav))
        with patch.object(Path, "stat", side_effect=OSError("EIO")):
            assert e.is_valid("t", "c", "r") is False


class TestUtteranceCacheManifest:
    def test_round_trip_and_set_get(self, tmp_path: Path):
        manifest = cm.UtteranceCacheManifest(book_title="U")
        manifest.set_entry(cm.UtteranceCacheEntry(utterance_hash="h1", wav_path="a.wav"))
        manifest.set_entry(cm.UtteranceCacheEntry(utterance_hash="h2", wav_path="b.wav"))
        # Replace existing
        manifest.set_entry(
            cm.UtteranceCacheEntry(utterance_hash="h1", wav_path="a2.wav")
        )
        assert len(manifest.entries) == 2
        assert manifest.get_entry("h1").wav_path == "a2.wav"
        assert manifest.get_entry("missing") is None

        p = tmp_path / cm.UTTERANCE_MANIFEST_FILENAME
        cm.save_utterance_manifest(manifest, p)
        loaded = cm.load_utterance_manifest(p)
        assert loaded is not None
        assert loaded.book_title == "U"
        assert loaded.get_entry("h2") is not None

    def test_load_missing_returns_none(self, tmp_path: Path):
        assert cm.load_utterance_manifest(tmp_path / "nope.json") is None

    def test_load_corrupt_returns_none(self, tmp_path: Path):
        p = tmp_path / "bad.json"
        p.write_text("@@@", encoding="utf-8")
        assert cm.load_utterance_manifest(p) is None

    def test_load_future_version_returns_none(self, tmp_path: Path):
        p = tmp_path / "f.json"
        p.write_text(
            json.dumps({"version": cm.UTTERANCE_MANIFEST_VERSION + 1, "entries": []}),
            encoding="utf-8",
        )
        assert cm.load_utterance_manifest(p) is None

    def test_entry_is_valid_variants(self, tmp_path: Path):
        wav = tmp_path / "u.wav"
        wav.write_bytes(b"abcd")
        ok = cm.UtteranceCacheEntry(utterance_hash="h", wav_path=str(wav), size_bytes=4)
        assert ok.is_valid() is True
        # size mismatch
        bad = cm.UtteranceCacheEntry(utterance_hash="h", wav_path=str(wav), size_bytes=99)
        assert bad.is_valid() is False
        # missing file
        gone = cm.UtteranceCacheEntry(utterance_hash="h", wav_path=str(tmp_path / "x.wav"))
        assert gone.is_valid() is False
        # empty file
        empty = tmp_path / "e.wav"
        empty.write_bytes(b"")
        assert cm.UtteranceCacheEntry(utterance_hash="h", wav_path=str(empty)).is_valid() is False


class TestCacheLayoutHelpers:
    def test_path_helpers(self, tmp_path: Path):
        root = cm.get_cache_root(tmp_path)
        assert root == tmp_path / ".audiobooker" / "cache"
        assert cm.get_chapters_dir(root).name == "chapters"
        assert cm.get_manifests_dir(root).name == "manifests"
        assert cm.get_chapter_wav_path(root, 3).name == "chapter_0003.wav"
        assert cm.get_manifest_path(root).name == cm.MANIFEST_FILENAME
        assert "chapter_0002" in cm.get_utterance_wav_dir(root, 2).name
        up = cm.get_utterance_manifest_path(root, 5)
        assert "chapter_0005" in up.name


# ---------------------------------------------------------------------------
# hash_utils.py
# ---------------------------------------------------------------------------

class TestBasicHashes:
    def test_sha256_text_stable_and_hex(self):
        a = hu.sha256_text("hello")
        assert a == hu.sha256_text("hello")
        assert len(a) == 64
        assert hu.sha256_text("hello") != hu.sha256_text("world")

    def test_sha256_json_order_independent(self):
        assert hu.sha256_json({"a": 1, "b": 2}) == hu.sha256_json({"b": 2, "a": 1})
        assert hu.sha256_json({"a": 1}) != hu.sha256_json({"a": 2})


class TestChapterTextHash:
    def test_falls_back_to_raw_text_when_no_utterances(self):
        ch = Chapter(index=0, title="T", raw_text="raw body")
        h = hu.chapter_text_hash(ch)
        assert h == hu.sha256_text("raw body")

    def test_uses_utterances_when_present(self):
        ch = Chapter(index=0, title="T", raw_text="raw")
        ch.utterances.append(
            Utterance(speaker="narrator", text="hi", utterance_type=UtteranceType.NARRATION)
        )
        h = hu.chapter_text_hash(ch)
        assert h != hu.sha256_text("raw")

    def test_intensity_change_busts_hash(self):
        ch1 = Chapter(index=0, title="T", raw_text="x")
        u1 = Utterance(speaker="a", text="t", emotion="angry",
                       utterance_type=UtteranceType.DIALOGUE)
        u1.intensity = 0.2
        ch1.utterances.append(u1)

        ch2 = Chapter(index=0, title="T", raw_text="x")
        u2 = Utterance(speaker="a", text="t", emotion="angry",
                       utterance_type=UtteranceType.DIALOGUE)
        u2.intensity = 0.9
        ch2.utterances.append(u2)

        assert hu.chapter_text_hash(ch1) != hu.chapter_text_hash(ch2)


class TestUtteranceTypeValue:
    def test_none_type_is_empty(self):
        class Bare:
            utterance_type = None
        assert hu._utterance_type_value(Bare()) == ""

    def test_missing_attr_is_empty(self):
        assert hu._utterance_type_value(object()) == ""

    def test_enum_value_extracted(self):
        u = Utterance(speaker="a", text="t", utterance_type=UtteranceType.PAUSE)
        assert hu._utterance_type_value(u) == UtteranceType.PAUSE.value


class TestCastingHash:
    def _casting(self) -> CastingTable:
        t = CastingTable()
        t.cast("narrator", "af_heart")
        t.cast("Alice", "af_bella")
        t.cast("Bob", "bm_george")
        return t

    def test_whole_table_when_chapter_none(self):
        t = self._casting()
        assert isinstance(hu.casting_hash(t), str)

    def test_voice_change_busts_hash(self):
        t1 = self._casting()
        t2 = self._casting()
        t2.cast("Alice", "bm_lewis")
        assert hu.casting_hash(t1) != hu.casting_hash(t2)

    def test_scoped_hash_differs_from_whole_table(self):
        t = self._casting()
        ch = Chapter(index=0, title="T", raw_text="x")
        ch.utterances.append(
            Utterance(speaker="Alice", text="hi", utterance_type=UtteranceType.DIALOGUE)
        )
        scoped = hu.casting_hash(t, ch)
        whole = hu.casting_hash(t)
        assert scoped != whole

    def test_uncompiled_chapter_falls_back_to_whole(self):
        t = self._casting()
        ch = Chapter(index=0, title="T", raw_text="x")  # no utterances
        assert hu.casting_hash(t, ch) == hu.casting_hash(t)


class TestEngineResolutionHash:
    def test_resolve_engine_name_from_string(self):
        cfg = ProjectConfig()
        assert hu._resolve_engine_name(cfg, "piper") == "piper"

    def test_resolve_engine_name_default(self, monkeypatch):
        monkeypatch.delenv(hu.ENGINE_ENV_VAR, raising=False)
        cfg = ProjectConfig()
        assert hu._resolve_engine_name(cfg) == hu.DEFAULT_ENGINE_NAME

    def test_resolve_engine_name_from_env(self, monkeypatch):
        monkeypatch.setenv(hu.ENGINE_ENV_VAR, "  envengine  ")
        cfg = ProjectConfig()
        assert hu._resolve_engine_name(cfg) == "envengine"

    def test_resolve_engine_name_config_non_default(self, monkeypatch):
        monkeypatch.delenv(hu.ENGINE_ENV_VAR, raising=False)
        cfg = ProjectConfig()
        cfg.tts_engine = "my-engine"
        assert hu._resolve_engine_name(cfg) == "my-engine"

    def test_canonical_instance_name_anonymous_fake(self):
        class _AnonFake:
            pass

        name = hu._canonical_engine_instance_name(_AnonFake())
        assert name.endswith("_AnonFake")

    def test_resolve_engine_name_from_instance(self):
        class _Fake:
            pass

        cfg = ProjectConfig()
        name = hu._resolve_engine_name(cfg, _Fake())
        assert "_Fake" in name

    def test_engine_distribution_version_unknown(self):
        assert hu._engine_distribution_version("definitely-not-a-dist-xyz") == "unknown"

    def test_engine_identity_shape(self):
        cfg = ProjectConfig()
        ident = hu.engine_identity(cfg, "piper")
        assert set(ident) == {"name", "version"}
        assert ident["name"] == "piper"


class TestRenderParamsHash:
    def test_emotion_preset_busts_hash(self):
        c1 = ProjectConfig()
        c1.emotion_preset = "neutral"
        c2 = ProjectConfig()
        c2.emotion_preset = "literary"
        assert hu.render_params_hash(c1, engine="e") != hu.render_params_hash(c2, engine="e")

    def test_output_profile_busts_hash(self):
        c = ProjectConfig()
        assert (
            hu.render_params_hash(c, engine="e", output_profile="acx")
            != hu.render_params_hash(c, engine="e", output_profile="podcast")
        )

    def test_engine_busts_hash(self):
        c = ProjectConfig()
        assert hu.render_params_hash(c, engine="a") != hu.render_params_hash(c, engine="b")

    def test_stable_for_same_inputs(self):
        c = ProjectConfig()
        assert hu.render_params_hash(c, engine="e") == hu.render_params_hash(c, engine="e")


class TestUtteranceHash:
    def test_knobs_override_busts_hash(self):
        u = Utterance(speaker="a", text="t", utterance_type=UtteranceType.DIALOGUE)
        base = hu.utterance_hash(u, "voice", "rp")
        faster = hu.utterance_hash(u, "voice", "rp", speed=1.5)
        assert base != faster

    def test_voice_change_busts_hash(self):
        u = Utterance(speaker="a", text="t", utterance_type=UtteranceType.DIALOGUE)
        assert hu.utterance_hash(u, "v1", "rp") != hu.utterance_hash(u, "v2", "rp")

    def test_resolves_knobs_from_casting_table(self):
        casting = CastingTable()
        casting.cast("Alice", "af_bella", speed=1.5)
        u = Utterance(speaker="Alice", text="t", utterance_type=UtteranceType.DIALOGUE)
        with_casting = hu.utterance_hash(u, "af_bella", "rp", casting)
        no_casting = hu.utterance_hash(u, "af_bella", "rp")
        # Casting resolves a non-default speed knob, changing the key.
        assert with_casting != no_casting


class TestDeliveryKnobHelpers:
    def test_delivery_knobs_none_character_defaults(self):
        assert hu._delivery_knobs(None) == {"speed": 1.0, "pitch_shift": 0.0, "emphasis": 1.0}

    def test_character_for_speaker_none_casting(self):
        assert hu._character_for_speaker(None, "x") is None

    def test_character_for_speaker_direct_and_alias(self):
        casting = CastingTable()
        char = casting.cast("Alice", "af_bella")
        char.aliases.append("Ali")
        # direct key
        assert hu._character_for_speaker(casting, "Alice") is char
        # via alias resolution
        assert hu._character_for_speaker(casting, "Ali") is char

    def test_casting_hash_scoped_resolves_alias(self):
        casting = CastingTable()
        casting.cast("narrator", "af_heart")
        char = casting.cast("Alice", "af_bella")
        char.aliases.append("Ali")
        ch = Chapter(index=0, title="T", raw_text="x")
        ch.utterances.append(
            Utterance(speaker="Ali", text="hi", utterance_type=UtteranceType.DIALOGUE)
        )
        # Does not raise and produces a scoped digest resolving the alias.
        assert isinstance(hu.casting_hash(casting, ch), str)

    def test_casting_hash_scoped_uncast_speaker(self):
        casting = CastingTable()
        casting.cast("narrator", "af_heart")
        ch = Chapter(index=0, title="T", raw_text="x")
        ch.utterances.append(
            Utterance(speaker="Stranger", text="hi", utterance_type=UtteranceType.DIALOGUE)
        )
        assert isinstance(hu.casting_hash(casting, ch), str)


# ---------------------------------------------------------------------------
# progress.py
# ---------------------------------------------------------------------------

class TestRenderProgressTracker:
    def test_start_finish_and_counts(self):
        t = RenderProgressTracker(total_chapters=4)
        t.start_chapter(0, "A", word_count=300)
        t.finish_chapter(0, render_elapsed_s=30.0)
        t.start_chapter(1, "B", word_count=600)
        t.finish_chapter(1, render_elapsed_s=60.0)
        assert t.rendered_count == 2
        assert t.completed_count == 2
        assert t.percent_complete == pytest.approx(50.0)
        assert t.avg_render_duration_s == pytest.approx(45.0)

    def test_start_chapter_replaces_existing(self):
        t = RenderProgressTracker(total_chapters=2)
        t.start_chapter(0, "A")
        t.start_chapter(0, "A-again", word_count=10)
        assert len(t.chapters) == 1
        assert t.chapters[0].title == "A-again"

    def test_mark_cached_and_failed(self):
        t = RenderProgressTracker(total_chapters=3)
        t.mark_cached(0, "A", duration_s=5.0)
        t.mark_failed(1, "B")
        assert t.cached_count == 1
        assert t.failed_count == 1
        # mark_cached replace path
        t.mark_cached(0, "A2")
        assert len(t.chapters) == 2

    def test_mark_failed_updates_existing(self):
        t = RenderProgressTracker(total_chapters=1)
        t.start_chapter(0, "A")
        t.mark_failed(0, "A")
        assert t.failed_count == 1
        assert len(t.chapters) == 1

    def test_percent_complete_zero_total_is_noop(self):
        t = RenderProgressTracker(total_chapters=0)
        assert t.percent_complete == 0.0

    def test_avg_duration_empty_is_zero(self):
        t = RenderProgressTracker(total_chapters=1)
        assert t.avg_render_duration_s == 0.0

    def test_estimated_wpm_default_without_data(self):
        t = RenderProgressTracker(total_chapters=1)
        assert t.estimated_wpm == 150.0

    def test_estimated_wpm_from_observed(self):
        t = RenderProgressTracker(total_chapters=1)
        t.start_chapter(0, "A", word_count=150)
        t.finish_chapter(0, render_elapsed_s=60.0)  # 150 words in 1 min
        assert t.estimated_wpm == pytest.approx(150.0)

    def test_eta_seconds_none_before_data(self):
        t = RenderProgressTracker(total_chapters=5)
        assert t.eta_seconds() is None

    def test_eta_seconds_zero_when_done(self):
        t = RenderProgressTracker(total_chapters=1)
        t.start_chapter(0, "A")
        t.finish_chapter(0, render_elapsed_s=10.0)
        assert t.eta_seconds() == 0.0

    def test_eta_seconds_estimate(self):
        t = RenderProgressTracker(total_chapters=3)
        t.start_chapter(0, "A")
        t.finish_chapter(0, render_elapsed_s=10.0)
        assert t.eta_seconds() == pytest.approx(20.0)

    def test_eta_display_variants(self):
        t = RenderProgressTracker(total_chapters=2)
        assert "estimating" in t.eta_display()
        t.start_chapter(0, "A")
        t.finish_chapter(0, render_elapsed_s=130.0)  # -> ~2m remaining for 1 left
        disp = t.eta_display()
        assert "remaining" in disp

    def test_eta_display_done(self):
        t = RenderProgressTracker(total_chapters=1)
        t.start_chapter(0, "A")
        t.finish_chapter(0, render_elapsed_s=5.0)
        assert t.eta_display() == "done"

    def test_eta_display_seconds_only(self):
        t = RenderProgressTracker(total_chapters=2)
        t.start_chapter(0, "A")
        t.finish_chapter(0, render_elapsed_s=5.0)  # 1 remaining * 5s
        assert t.eta_display() == "~5s remaining"

    def test_summary_includes_failed(self):
        t = RenderProgressTracker(total_chapters=3)
        t.mark_cached(0, "A")
        t.mark_failed(1, "B")
        s = t.summary()
        assert "cached" in s
        assert "failed" in s
        assert "of 3 total" in s

    def test_format_chapter_status(self):
        t = RenderProgressTracker(total_chapters=4)
        t.mark_cached(0, "A")
        line = t.format_chapter_status(1, "Chapter Two")
        assert "[2/4]" in line
        assert "Chapter Two" in line
        assert "cached" in line

    def test_elapsed_is_nonnegative(self):
        t = RenderProgressTracker(total_chapters=1)
        assert t.elapsed_s >= 0.0


# ---------------------------------------------------------------------------
# failure_report.py
# ---------------------------------------------------------------------------

class TestRenderFailureReport:
    def test_construct_stamps_timestamp(self):
        r = RenderFailureReport(book_title="B")
        assert r.timestamp  # auto-stamped

    def test_add_failure_with_utterance(self):
        r = RenderFailureReport(book_title="B", total_chapters=2)
        try:
            raise RuntimeError("boom")
        except RuntimeError as e:
            r.add_failure(
                chapter_index=1,
                chapter_title="Ch 2",
                error=e,
                utterance_index=3,
                speaker="Alice",
                text_preview="x" * 300,
                voice_id="af_bella",
                emotion="angry",
            )
        assert r.failed_count == 1
        fc = r.failed_chapters[0]
        assert fc.chapter_index == 1
        assert fc.error_message == "boom"
        assert fc.stack_trace  # traceback captured
        assert fc.failed_utterance is not None
        assert len(fc.failed_utterance.text_preview) == 200  # truncated

    def test_add_failure_without_utterance(self):
        r = RenderFailureReport()
        r.add_failure(0, "Ch 1", RuntimeError("nope"))
        assert r.failed_chapters[0].failed_utterance is None

    def test_to_json_round_trip(self):
        r = RenderFailureReport(book_title="B", total_chapters=1)
        r.add_failure(0, "Ch 1", ValueError("bad"))
        text = r.to_json()
        assert '"book_title": "B"' in text
        restored = RenderFailureReport.from_dict(json.loads(text))
        assert restored.book_title == "B"
        assert restored.failed_chapters[0].error_message == "bad"

    def test_save_returns_none_without_cache_dir(self):
        r = RenderFailureReport()
        assert r.save() is None

    def test_save_to_cache_dir(self, tmp_path: Path):
        r = RenderFailureReport(cache_dir=str(tmp_path))
        r.add_failure(0, "Ch 1", RuntimeError("x"))
        out = r.save()
        assert out is not None
        assert out.exists()
        assert out.name == "render_failure_report.json"

    def test_save_explicit_path_and_load(self, tmp_path: Path):
        r = RenderFailureReport(book_title="B")
        r.add_failure(0, "Ch 1", RuntimeError("x"))
        p = tmp_path / "nested" / "report.json"
        out = r.save(p)
        assert out == p
        loaded = RenderFailureReport.load(p)
        assert loaded.book_title == "B"
        assert loaded.failed_chapters[0].chapter_title == "Ch 1"


# ---------------------------------------------------------------------------
# protocols.py
# ---------------------------------------------------------------------------

class TestRunResult:
    def test_none_streams_normalized_to_empty(self):
        r = RunResult(returncode=0, stdout=None, stderr=None)  # type: ignore[arg-type]
        assert r.stdout == ""
        assert r.stderr == ""

    def test_str_streams_preserved(self):
        r = RunResult(returncode=0, stdout="out", stderr="err")
        assert r.stdout == "out"
        assert r.stderr == "err"


class TestSynthesisResult:
    def test_defaults(self):
        r = SynthesisResult(audio_path=Path("x.wav"), duration_seconds=1.0)
        assert r.warnings == []


class TestTTSEngineProtocolDefaults:
    def test_default_capabilities_body(self):
        """The default capabilities() body on the Protocol class is callable."""
        from audiobooker.renderer.protocols import TTSEngine

        caps = TTSEngine.capabilities(object())
        assert caps["thread_safe"] is False
        assert caps["ssml"] is False
        assert set(caps) >= {"streaming", "emotions", "ssml", "multi_speaker", "thread_safe"}


# ---------------------------------------------------------------------------
# ffmpeg_runner.py
# ---------------------------------------------------------------------------

class TestFFmpegRunner:
    def test_as_text_coercions(self):
        from audiobooker.renderer.ffmpeg_runner import _as_text

        assert _as_text(None) == ""
        assert _as_text(b"ab") == "ab"
        assert _as_text(123) == "123"

    def test_run_handles_nonzero_rc(self):
        from audiobooker.renderer.ffmpeg_runner import RealFFmpegRunner

        class _Proc:
            returncode = 2
            stdout = "o"
            stderr = "boom"

        runner = RealFFmpegRunner()
        with patch("subprocess.run", return_value=_Proc()):
            result = runner.run(["ffmpeg", "-x"])
        assert result.returncode == 2
        assert result.stderr == "boom"

    def test_run_file_not_found(self):
        from audiobooker.renderer.ffmpeg_runner import RealFFmpegRunner

        runner = RealFFmpegRunner()
        with patch("subprocess.run", side_effect=FileNotFoundError()):
            result = runner.run(["ffmpeg"])
        assert result.returncode == -1
        assert "not found" in result.stderr

    def test_run_oserror_branch(self):
        from audiobooker.renderer.ffmpeg_runner import RealFFmpegRunner

        runner = RealFFmpegRunner()
        with patch("subprocess.run", side_effect=OSError("exec format error")):
            result = runner.run(["ffmpeg"])
        assert result.returncode == -1
        assert "could not be executed" in result.stderr

    def test_available_false_when_missing(self):
        from audiobooker.renderer.ffmpeg_runner import RealFFmpegRunner

        runner = RealFFmpegRunner()
        with patch("subprocess.run", side_effect=FileNotFoundError()):
            assert runner.available() is False


# ---------------------------------------------------------------------------
# engine.py — pure-logic & guard branches (no TTS backend)
# ---------------------------------------------------------------------------

class TestParseChapterRanges:
    def test_simple_range(self):
        from audiobooker.renderer.engine import parse_chapter_ranges

        assert parse_chapter_ranges("1-5") == {0, 1, 2, 3, 4}

    def test_mixed(self):
        from audiobooker.renderer.engine import parse_chapter_ranges

        assert parse_chapter_ranges("1,3,5") == {0, 2, 4}
        assert parse_chapter_ranges("1-3,7-9") == {0, 1, 2, 6, 7, 8}

    def test_blank_parts_skipped(self):
        from audiobooker.renderer.engine import parse_chapter_ranges

        assert parse_chapter_ranges("1,,2") == {0, 1}

    def test_invalid_range_raises(self):
        from audiobooker.renderer.engine import parse_chapter_ranges

        with pytest.raises(ValueError, match="Invalid chapter range"):
            parse_chapter_ranges("5-2")

    def test_zero_number_raises(self):
        from audiobooker.renderer.engine import parse_chapter_ranges

        with pytest.raises(ValueError, match="Invalid chapter number"):
            parse_chapter_ranges("0")


class TestFilterChaptersBySelection:
    def _chapters(self, n=5):
        return [Chapter(index=i, title=f"C{i}", raw_text="x") for i in range(n)]

    def test_include_by_index(self):
        from audiobooker.renderer.engine import filter_chapters_by_selection

        kept = filter_chapters_by_selection(self._chapters(), include_ranges="1,3")
        assert [c.index for c in kept] == [0, 2]

    def test_exclude(self):
        from audiobooker.renderer.engine import filter_chapters_by_selection

        kept = filter_chapters_by_selection(self._chapters(), exclude_ranges="1")
        assert [c.index for c in kept] == [1, 2, 3, 4]

    def test_no_filters_returns_all(self):
        from audiobooker.renderer.engine import filter_chapters_by_selection

        chapters = self._chapters(3)
        assert filter_chapters_by_selection(chapters) == chapters


class TestShouldUseSsmlAndThreadSafe:
    def test_should_use_ssml_true(self):
        from audiobooker.renderer.engine import should_use_ssml

        class E:
            def capabilities(self):
                return {"ssml": True}

        assert should_use_ssml(E()) is True

    def test_should_use_ssml_false_and_missing(self):
        from audiobooker.renderer.engine import should_use_ssml

        class NoCaps:
            pass

        assert should_use_ssml(NoCaps()) is False

    def test_thread_safe_opt_in(self):
        from audiobooker.renderer.engine import engine_is_thread_safe

        class Safe:
            def capabilities(self):
                return {"thread_safe": True}

        class Unsafe:
            def capabilities(self):
                return {"thread_safe": False}

        class NonDict:
            def capabilities(self):
                return "nope"

        assert engine_is_thread_safe(Safe()) is True
        assert engine_is_thread_safe(Unsafe()) is False
        assert engine_is_thread_safe(NonDict()) is False


class TestEmphasisAndSsml:
    def test_emphasis_bands(self):
        from audiobooker.renderer.engine import _emphasis_for

        assert _emphasis_for("angry", 0.1) == "reduced"
        assert _emphasis_for("angry", 0.5) == "moderate"
        # None intensity -> full preset level (not "reduced"/"moderate" banded)
        assert _emphasis_for("angry", None) in {"moderate", "strong", "reduced"}

    def test_pause_break_ms_parsing(self):
        from audiobooker.renderer.engine import _pause_break_ms, SPEAKER_CHANGE_BREAK_MS

        assert _pause_break_ms("pause:1000ms") == 1000
        assert _pause_break_ms("pause:2s") == 2000
        assert _pause_break_ms("500") == 500
        assert _pause_break_ms("garbage") == SPEAKER_CHANGE_BREAK_MS

    def test_preprocess_ssml_empty(self):
        from audiobooker.renderer.engine import preprocess_ssml

        assert preprocess_ssml([]) == "<speak></speak>"

    def test_preprocess_ssml_pause_and_direction(self):
        from audiobooker.renderer.engine import preprocess_ssml

        utts = [
            Utterance(speaker="narrator", text="pause:1000ms",
                      utterance_type=UtteranceType.PAUSE),
            Utterance(speaker="narrator", text="stage note",
                      utterance_type=UtteranceType.DIRECTION),
            Utterance(speaker="narrator", text="Hello & <world>",
                      utterance_type=UtteranceType.NARRATION),
        ]
        ssml = preprocess_ssml(utts)
        assert '<break time="1000ms"/>' in ssml
        assert "stage note" not in ssml  # direction skipped
        assert "&amp;" in ssml  # XML-escaped

    def test_preprocess_ssml_with_voices(self):
        from audiobooker.renderer.engine import preprocess_ssml

        utts = [
            Utterance(speaker="Alice", text="Hi",
                      utterance_type=UtteranceType.DIALOGUE),
        ]
        ssml = preprocess_ssml(utts, voices={"alice": "af_bella"})
        assert '<voice name="af_bella">' in ssml


class TestEngineRegistry:
    def test_list_registered_includes_default(self):
        from audiobooker.renderer.engine import list_registered_engines, DEFAULT_ENGINE_NAME

        assert DEFAULT_ENGINE_NAME in list_registered_engines()

    def test_get_default_engine_unknown_raises(self, monkeypatch):
        from audiobooker.renderer.engine import get_default_engine, EngineNotFoundError

        monkeypatch.delenv("AUDIOBOOKER_ENGINE", raising=False)
        with patch(
            "audiobooker.renderer.engine._load_engine_entry_points", return_value={}
        ):
            with pytest.raises(EngineNotFoundError) as exc:
                get_default_engine("no-such-engine")
        assert exc.value.code == "INPUT_UNKNOWN_ENGINE"
        assert exc.value.retryable is False
        structured = exc.value.structured()
        assert structured["code"] == "INPUT_UNKNOWN_ENGINE"
        assert "no-such-engine" in structured["message"]

    def test_get_default_engine_default_needs_soundboard(self, monkeypatch):
        from audiobooker.renderer.engine import get_default_engine

        monkeypatch.delenv("AUDIOBOOKER_ENGINE", raising=False)
        with patch.dict("sys.modules", {
            "voice_soundboard": None,
            "voice_soundboard.dialogue": None,
            "voice_soundboard.dialogue.engine": None,
        }):
            with pytest.raises(ImportError, match="voice-soundboard"):
                get_default_engine()


class TestRenderSummaryAndError:
    def test_summary_complete_and_retail_ready(self):
        from audiobooker.renderer.engine import RenderSummary

        s = RenderSummary(output_path=Path("b.m4b"), rendered=2, total=2)
        assert s.is_complete is True
        assert s.is_retail_ready is True
        assert s.degradations == []

    def test_summary_incomplete_and_degraded(self):
        from audiobooker.renderer.engine import RenderSummary

        s = RenderSummary(
            output_path=Path("b.m4b"),
            rendered=1,
            total=2,
            failed=1,
            missing_chapters=[1],
            chapters_embedded=False,
            chapter_error="mux failed",
            mastering_applied=False,
            mastering_error="loudnorm failed",
        )
        assert s.is_complete is False
        assert s.is_retail_ready is False
        notes = s.degradations
        assert any("missing" in n for n in notes)
        assert any("chapter navigation" in n for n in notes)
        assert any("mastering" in n for n in notes)

    def test_render_error_structured(self):
        from audiobooker.renderer.engine import RenderError

        err = RenderError("boom")
        assert str(err) == "boom"
        assert err.code == "RUNTIME_RENDER"
        assert err.retryable is True
        s = err.structured()
        assert s["message"] == "boom"

    def test_render_error_carries_summary(self):
        from audiobooker.renderer.engine import RenderError, RenderSummary

        summary = RenderSummary(output_path=Path("b.m4b"))
        err = RenderError("x", summary=summary, code="CUSTOM", retryable=False)
        assert err.summary is summary
        assert err.code == "CUSTOM"
        assert err.retryable is False


class TestRenderChapterGuards:
    def test_empty_utterances_raises(self, tmp_path: Path):
        from audiobooker.renderer.engine import render_chapter
        from tests.fakes.fake_tts import FakeTTSEngine

        ch = Chapter(index=0, title="Empty", raw_text="x")
        casting = CastingTable()
        casting.cast("narrator", "af_heart")
        with pytest.raises(ValueError, match="no utterances"):
            render_chapter(ch, casting, tmp_path / "x.wav", engine=FakeTTSEngine())


# ---------------------------------------------------------------------------
# output.py — pure-logic & guard branches (no FFmpeg)
# ---------------------------------------------------------------------------

class TestOutputPureLogic:
    def test_resolve_loudnorm_profile_default(self):
        from audiobooker.renderer.output import _resolve_loudnorm_profile, LOUDNORM_PROFILES

        assert _resolve_loudnorm_profile(None) == LOUDNORM_PROFILES["podcast"]
        assert _resolve_loudnorm_profile("") == LOUDNORM_PROFILES["podcast"]

    def test_resolve_loudnorm_profile_known(self):
        from audiobooker.renderer.output import _resolve_loudnorm_profile, LOUDNORM_PROFILES

        assert _resolve_loudnorm_profile("acx") == LOUDNORM_PROFILES["acx"]

    def test_resolve_loudnorm_profile_unknown_falls_back(self):
        from audiobooker.renderer.output import _resolve_loudnorm_profile, LOUDNORM_PROFILES

        assert _resolve_loudnorm_profile("bogus") == LOUDNORM_PROFILES["podcast"]

    def test_escape_ffmpeg_metadata(self):
        from audiobooker.renderer.output import _escape_ffmpeg_metadata

        out = _escape_ffmpeg_metadata("a;b#c\\d")
        assert "\\;" in out
        assert "\\#" in out
        assert "\\\\" in out

    def test_escape_ffmpeg_metadata_strips_control(self):
        from audiobooker.renderer.output import _escape_ffmpeg_metadata

        assert "\x00" not in _escape_ffmpeg_metadata("a\x00b")

    def test_sanitize_metadata_value(self):
        from audiobooker.renderer.output import _sanitize_metadata_value

        assert _sanitize_metadata_value("  a\nb\r c  ") == "a b  c"

    def test_escape_concat_path(self):
        from audiobooker.renderer.output import _escape_concat_path

        assert _escape_concat_path("it's") == "it'\\''s"

    def test_ffmpeg_output_format_args(self):
        from audiobooker.renderer.output import _ffmpeg_output_format_args

        assert _ffmpeg_output_format_args(Path("a.wav")) == []
        assert _ffmpeg_output_format_args(Path("a.wav.tmp")) == ["-f", "wav"]

    def test_cue_quoted_folds_quotes(self):
        from audiobooker.renderer.output import _cue_quoted

        assert '"' not in _cue_quoted('The "Quiet" Room')

    def test_safe_chapter_filename(self):
        from audiobooker.renderer.output import _safe_chapter_filename

        assert _safe_chapter_filename("Chapter One", 0) == "01_Chapter One"
        # punctuation-only collapses to chapter_NN
        assert _safe_chapter_filename("???", 4).endswith("chapter_05")
        # length bounded
        long = _safe_chapter_filename("x" * 200, 0)
        assert len(long) <= 64

    def test_metadata_ffmetadata_lines_none(self):
        from audiobooker.renderer.output import _metadata_ffmetadata_lines

        assert _metadata_ffmetadata_lines(None) == []

    def test_assembly_result_defaults(self):
        from audiobooker.renderer.output import AssemblyResult

        r = AssemblyResult(output_path=Path("x.m4b"), chapters_embedded=True)
        assert r.mastering_applied is True
        assert r.chapter_error == ""

    def test_check_ffmpeg_cached_false(self):
        from audiobooker.renderer import output

        output.reset_ffmpeg_cache()
        with patch("subprocess.run", side_effect=OSError("no ffmpeg")):
            assert output.check_ffmpeg() is False
            # cached: a second call does not re-spawn
            assert output.check_ffmpeg() is False
        output.reset_ffmpeg_cache()

    def test_get_audio_duration_error_returns_zero(self, tmp_path: Path):
        from audiobooker.renderer.output import get_audio_duration

        with patch("subprocess.run", side_effect=OSError("no ffprobe")):
            assert get_audio_duration(tmp_path / "x.wav") == 0.0

    def test_generate_chapter_metadata_single(self, tmp_path: Path):
        from audiobooker.renderer.output import generate_chapter_metadata

        meta = generate_chapter_metadata([(tmp_path / "a.wav", "Ch 1", 10.0)], 2000)
        assert ";FFMETADATA1" in meta
        assert "START=0" in meta
        assert "END=10000" in meta
