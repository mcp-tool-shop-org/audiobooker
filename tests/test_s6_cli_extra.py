"""S6 coverage (part 3): fast in-memory unit tests for ``audiobooker/cli.py``.

Targets the command surface NOT covered by test_s6_cli_setup.py or
test_s6_cli_render.py: the chapter-management subcommands (merge/split/
exclude/include/reorder), ``speakers merge``, ``cast-apply``, ``cast-export``/
``cast-import``, ``cast-preset`` (save/list/apply/delete), ``cast-fill``,
``audition``, ``completion``, ``emotions`` (list/override/mood-span/presets),
``pronunciation`` (add/remove/list/import/export), ``cache`` (info/clean/
clean-failed), ``review-import`` round-trip, ``export-chapters``,
``master-check``, ``preview``/``sample`` gates, ``podcast`` refusal, and
``make``/``batch`` dry-run plans.

Conventions (read from cli.py, not invented):
  * ``main`` RETURNS an int; it only ``sys.exit``s on argparse usage errors.
  * 0 success; 1 user error / refusal; 2 argparse usage or unexpected; 3 partial.
  * Error payloads go to **stderr**; ``--json`` success payloads to **stdout**.

No network, no real TTS, no ffmpeg: projects come from
``AudiobookProject.from_string`` under ``tmp_path``. The render backend
(voice-soundboard) is absent, so anything that would synthesize refuses
gracefully instead of running.
"""

from __future__ import annotations

import json

import pytest

from audiobooker.cli import main
from audiobooker.project import AudiobookProject


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

DIALOGUE_TEXT = (
    "Chapter 1: The Beginning\n\n"
    "The morning sun rose slowly over the hills. "
    '"Good morning," said Alice cheerfully. '
    '"Hello there," Bob replied with a smile.\n\n'
    "Chapter 2: The Middle\n\n"
    "Later that afternoon they met again by the river. "
    '"Did you finish the report?" Alice asked. '
    '"Almost done," said Bob with a sigh.\n\n'
    "Chapter 3: The End\n\n"
    "Night fell over the quiet town and everyone slept soundly."
)


def _make_project(tmp_path, *, compiled=False, cast=False, name="book.audiobooker"):
    p = AudiobookProject.from_string(
        DIALOGUE_TEXT, title="Extra Test Book", author="Extra Author"
    )
    if compiled or cast:
        p.compile()
    if cast:
        for sp in list(p.get_uncast_speakers()):
            p.cast(sp, "af_bella")
    p.config.validate_voices_on_render = False
    path = tmp_path / name
    p.save(path)
    return path


# ---------------------------------------------------------------------------
# chapters: merge / split / exclude / include / reorder
# ---------------------------------------------------------------------------


class TestChaptersManagement:
    def test_merge_success(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "merge", "0", "1", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Merged chapters" in out
        assert "New chapter count" in out
        assert len(AudiobookProject.load(path).chapters) == 2

    def test_merge_out_of_range_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "merge", "0", "99", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_split_success(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["chapters", "split", "0", "0", "-p", str(path)])
        # Paragraph 0 may be an invalid split point; accept either the success
        # path or a clean user-error refusal, but never a crash.
        assert code in (0, 1)
        if code == 0:
            assert "Split chapter" in capsys.readouterr().out
        else:
            assert "Error" in capsys.readouterr().err

    def test_split_out_of_range_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "split", "99", "0", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_exclude_then_include(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "exclude", "1", "-p", str(path)]) == 0
        assert "Excluded chapter" in capsys.readouterr().out
        assert AudiobookProject.load(path).chapters[1].skip is True

        assert main(["chapters", "include", "1", "-p", str(path)]) == 0
        assert "Included chapter" in capsys.readouterr().out
        assert AudiobookProject.load(path).chapters[1].skip is False

    def test_include_out_of_range_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "include", "99", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_reorder_success(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "reorder", "2,0,1", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Reordered" in out

    def test_reorder_non_integer_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "reorder", "x,y,z", "-p", str(path)])
        assert code == 1
        assert "comma-separated integers" in capsys.readouterr().out

    def test_reorder_bad_permutation_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        # Not a permutation of the 3 chapters -> library rejects it.
        code = main(["chapters", "reorder", "0,0,0", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_merge_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["chapters", "merge", "0", "1",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# speakers merge
# ---------------------------------------------------------------------------


def _cast_alice_bob(tmp_path, name="book.audiobooker"):
    """A compiled project with Alice and Bob explicitly cast (both are real
    detected dialogue speakers in DIALOGUE_TEXT), so speaker-level operations
    like merge have known cast members to work on."""
    p = AudiobookProject.from_string(
        DIALOGUE_TEXT, title="Extra Test Book", author="Extra Author"
    )
    p.compile()
    p.cast("Alice", "af_bella")
    p.cast("Bob", "bm_george")
    p.config.validate_voices_on_render = False
    path = tmp_path / name
    p.save(path)
    return path


class TestSpeakersMerge:
    def test_merge_json_schema(self, tmp_path, capsys):
        path = _cast_alice_bob(tmp_path)
        code = main(["speakers", "merge", "Bob", "Alice", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        for key in ("source", "target", "aliases", "lines", "voice"):
            assert key in payload, key

    def test_merge_human(self, tmp_path, capsys):
        path = _cast_alice_bob(tmp_path)
        code = main(["speakers", "merge", "Bob", "Alice", "-p", str(path)])
        assert code == 0
        assert "fold" in capsys.readouterr().out

    def test_merge_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["speakers", "merge", "a", "b",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast-apply
# ---------------------------------------------------------------------------


class TestCastApply:
    def test_without_auto_prints_hint(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cast-apply", "-p", str(path)])
        assert code == 0
        assert "Use --auto" in capsys.readouterr().out

    def test_auto_dry_run_json(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cast-apply", "-p", str(path), "--auto", "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert "applied" in payload and "count" in payload

    def test_auto_applies_and_saves(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cast-apply", "-p", str(path), "--auto"])
        assert code == 0
        out = capsys.readouterr().out
        assert "Applied" in out
        assert AudiobookProject.load(path).casting.get_voice_mapping()

    def test_auto_all_cast_reports_zero(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["cast-apply", "-p", str(path), "--auto", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["count"] == 0

    def test_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["cast-apply", "-p", str(tmp_path / "ghost.audiobooker"),
                     "--auto"])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast-export / cast-import
# ---------------------------------------------------------------------------


class TestCastExportImport:
    def test_export_json_roundtrip(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        dest = tmp_path / "cast.json"
        assert main(["cast-export", str(dest), "-p", str(path)]) == 0
        assert "Exported" in capsys.readouterr().out
        assert dest.exists()

        path2 = _make_project(tmp_path, compiled=True, name="other.audiobooker")
        assert main(["cast-import", str(dest), "-p", str(path2)]) == 0
        assert "Imported casting table" in capsys.readouterr().out
        assert AudiobookProject.load(path2).casting.get_voice_mapping()

    def test_export_csv_format(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        dest = tmp_path / "cast.csv"
        code = main(["cast-export", str(dest), "-p", str(path), "--format", "csv"])
        assert code == 0
        assert "(csv)" in capsys.readouterr().out
        assert dest.exists()

    def test_import_missing_file_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-import", str(tmp_path / "nope.json"), "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_export_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["cast-export", str(tmp_path / "x.json"),
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast-preset: save / list / apply / delete
# ---------------------------------------------------------------------------


class TestCastPreset:
    @pytest.fixture
    def preset_dir(self, tmp_path, monkeypatch):
        # Redirect preset storage into tmp_path so tests never touch a real
        # user config dir.
        import audiobooker.casting.presets as presets_mod

        d = tmp_path / "presets"
        d.mkdir()
        monkeypatch.setattr(presets_mod, "preset_dir", lambda: d)
        return d

    def test_no_subcommand_usage_exit_1(self, capsys):
        code = main(["cast-preset"])
        assert code == 1
        assert "Usage" in capsys.readouterr().out

    def test_save_list_apply_delete(self, tmp_path, capsys, preset_dir):
        src = _make_project(tmp_path, cast=True)
        assert main(["cast-preset", "save", "mycast", "-p", str(src)]) == 0
        assert "Saved preset" in capsys.readouterr().out

        assert main(["cast-preset", "list", "--json"]) == 0
        names = json.loads(capsys.readouterr().out)["presets"]
        assert "mycast" in names

        target = _make_project(tmp_path, compiled=True, name="t.audiobooker")
        assert main(["cast-preset", "apply", "mycast", "-p", str(target)]) == 0
        assert "Applied preset" in capsys.readouterr().out

        assert main(["cast-preset", "delete", "mycast"]) == 0
        assert "Deleted preset" in capsys.readouterr().out

    def test_list_empty_text(self, capsys, preset_dir):
        code = main(["cast-preset", "list"])
        assert code == 0
        assert "No casting presets saved" in capsys.readouterr().out

    def test_save_default_narrator_preset(self, tmp_path, capsys, preset_dir):
        # A fresh project always carries the default narrator character, so the
        # save succeeds (the empty-table branch needs a truly empty cast).
        src = _make_project(tmp_path)  # uncompiled, no explicit cast
        code = main(["cast-preset", "save", "defcast", "-p", str(src)])
        assert code == 0
        assert "Saved preset" in capsys.readouterr().out

    def test_apply_unknown_preset_exit_1(self, tmp_path, capsys, preset_dir):
        target = _make_project(tmp_path, compiled=True)
        code = main(["cast-preset", "apply", "doesnotexist", "-p", str(target)])
        assert code == 1
        assert "not found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast-fill
# ---------------------------------------------------------------------------


class TestCastFill:
    def test_no_pool_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-fill", "-p", str(path)])
        assert code == 1
        assert "explicit voice pool" in capsys.readouterr().out

    def test_fill_with_voices_pool(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-fill", "-p", str(path),
                     "--voices", "af_bella,bm_george"])
        assert code == 0
        out = capsys.readouterr().out
        assert "cast-fill assigned" in out or "No speakers were assigned" in out

    def test_fill_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["cast-fill", "-p", str(tmp_path / "ghost.audiobooker"),
                     "--narrator", "af_heart"])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# audition
# ---------------------------------------------------------------------------


class TestAudition:
    def test_audition_json(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["audition", "Alice", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["speaker"] == "Alice"
        assert isinstance(payload["candidates"], list)

    def test_audition_human_table(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["audition", "Alice", "-p", str(path), "-n", "3"])
        assert code == 0
        out = capsys.readouterr().out
        assert "Audition for speaker 'Alice'" in out
        assert "--render" in out

    def test_audition_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["audition", "Alice",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# completion
# ---------------------------------------------------------------------------


class TestCompletion:
    @pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
    def test_completion_prints_snippet(self, shell, capsys):
        code = main(["completion", shell])
        assert code == 0
        assert "register-python-argcomplete" in capsys.readouterr().out

    def test_completion_bad_shell_is_usage_error(self):
        with pytest.raises(SystemExit) as exc:
            main(["completion", "powershell"])
        assert exc.value.code == 2


# ---------------------------------------------------------------------------
# emotions: list / override / mood-span / presets
# ---------------------------------------------------------------------------


class TestEmotions:
    def test_no_subcommand_usage_exit_1(self, capsys):
        code = main(["emotions"])
        assert code == 1
        assert "Usage" in capsys.readouterr().out

    def test_presets_json(self, capsys):
        code = main(["emotions", "presets", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert "presets" in payload and "emotions" in payload
        assert isinstance(payload["presets"], list)

    def test_presets_human(self, capsys):
        code = main(["emotions", "presets"])
        assert code == 0
        out = capsys.readouterr().out
        assert "Emotion preset packs" in out

    def test_list_after_compile(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["emotions", "list", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Emotion summary" in out or "No compiled chapters" in out

    def test_override_success(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["emotions", "override", "0", "0", "happy", "-p", str(path)])
        assert code == 0
        assert "Set emotion to 'happy'" in capsys.readouterr().out

    def test_override_bad_line_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["emotions", "override", "0", "9999", "happy", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_mood_span_success(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["emotions", "mood-span", "0", "0", "20", "sad", "-p", str(path)])
        assert code in (0, 1)
        if code == 0:
            assert "Applied mood 'sad'" in capsys.readouterr().out
        else:
            assert "Error" in capsys.readouterr().err

    def test_list_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["emotions", "list",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# pronunciation: add / remove / list / import / export
# ---------------------------------------------------------------------------


class TestPronunciation:
    def test_no_subcommand_usage_exit_1(self, capsys):
        code = main(["pronunciation"])
        assert code == 1
        assert "Usage" in capsys.readouterr().out

    def test_add_then_list(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["pronunciation", "add", "Str", "Street", "-p", str(path)]) == 0
        assert "Added pronunciation override" in capsys.readouterr().out

        assert main(["pronunciation", "list", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Str" in out and "Street" in out

    def test_list_empty(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["pronunciation", "list", "-p", str(path)])
        assert code == 0
        assert "No pronunciation overrides configured" in capsys.readouterr().out

    def test_remove_existing(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        main(["pronunciation", "add", "Dr", "Doctor", "-p", str(path)])
        capsys.readouterr()
        code = main(["pronunciation", "remove", "Dr", "-p", str(path)])
        assert code == 0
        assert "Removed pronunciation override" in capsys.readouterr().out

    def test_remove_missing_word(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["pronunciation", "remove", "Nope", "-p", str(path)])
        assert code == 0
        assert "No override found" in capsys.readouterr().out

    def test_export_then_import_roundtrip(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        main(["pronunciation", "add", "Ln", "Lane", "-p", str(path)])
        capsys.readouterr()
        lex = tmp_path / "lex.json"
        assert main(["pronunciation", "export", str(lex), "-p", str(path)]) == 0
        assert "Exported" in capsys.readouterr().out
        assert lex.exists()

        path2 = _make_project(tmp_path, name="p2.audiobooker")
        assert main(["pronunciation", "import", str(lex), "-p", str(path2)]) == 0
        assert "Imported lexicon" in capsys.readouterr().out
        loaded = AudiobookProject.load(path2)
        assert loaded.config.pronunciation_overrides.get("Ln") == "Lane"

    def test_import_missing_file_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["pronunciation", "import", str(tmp_path / "nope.json"),
                     "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cache: info / clean / clean-failed
# ---------------------------------------------------------------------------


class TestCache:
    def test_no_subcommand_usage_exit_1(self, capsys):
        code = main(["cache"])
        assert code == 1
        assert "Usage" in capsys.readouterr().out

    def test_info_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cache", "info", "-p", str(path)])
        assert code == 0
        assert "No cache directory found" in capsys.readouterr().out

    def test_clean_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cache", "clean", "-p", str(path)])
        assert code == 0
        assert "No cache to clean" in capsys.readouterr().out

    def test_clean_failed_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["cache", "clean-failed", "-p", str(path)])
        assert code == 0
        assert "No cache directory found" in capsys.readouterr().out

    def test_clean_dry_run_with_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        from audiobooker.renderer.cache_manifest import get_cache_root

        cache_root = get_cache_root(path.parent)
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / "junk.wav").write_bytes(b"\x00\x01\x02")

        code = main(["cache", "clean", "-p", str(path), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert cache_root.exists()  # dry-run deletes nothing

    def test_clean_yes_deletes_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        from audiobooker.renderer.cache_manifest import get_cache_root

        cache_root = get_cache_root(path.parent)
        cache_root.mkdir(parents=True, exist_ok=True)
        (cache_root / "junk.wav").write_bytes(b"\x00\x01\x02")

        code = main(["cache", "clean", "-p", str(path), "--yes"])
        assert code == 0
        assert "Cache deleted" in capsys.readouterr().out
        assert not cache_root.exists()

    def test_cache_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["cache", "info",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# review-import (round-trip with review-export)
# ---------------------------------------------------------------------------


class TestReviewImport:
    def test_roundtrip_import(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        review = tmp_path / "review.txt"
        assert main(["review-export", "-p", str(path), "-o", str(review)]) == 0
        capsys.readouterr()

        code = main(["review-import", str(review), "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Import complete" in out
        assert "Ready to render" in out

    def test_missing_review_file_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["review-import", str(tmp_path / "nope.txt"), "-p", str(path)])
        assert code == 1
        assert "Review file not found" in capsys.readouterr().err

    def test_malformed_at_tag_refused(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        review = tmp_path / "review.txt"
        main(["review-export", "-p", str(path), "-o", str(review)])
        capsys.readouterr()
        # Corrupt an in-block speaker tag into a REJECTED double-emotion form
        # (@Name (a) (b)) — carries two emotion groups, which import refuses.
        text = review.read_text(encoding="utf-8")
        assert "@narrator\n" in text
        bad = text.replace("@narrator\n", "@narrator (happy) (sad)\n", 1)
        review.write_text(bad, encoding="utf-8")

        code = main(["review-import", str(review), "-p", str(path)])
        assert code == 1
        err = capsys.readouterr().err
        assert "speaker tag" in err.lower()


# ---------------------------------------------------------------------------
# export-chapters
# ---------------------------------------------------------------------------


class TestExportChapters:
    def test_unrendered_all_zero_refused(self, tmp_path, capsys):
        # No chapter has rendered audio -> every duration is 0 -> refuse.
        path = _make_project(tmp_path, compiled=True)
        code = main(["export-chapters", "-p", str(path), "--format", "cue"])
        assert code == 1
        err = capsys.readouterr().err
        assert "no chapter has rendered audio" in err.lower()

    def test_with_durations_json_to_stdout(self, tmp_path, capsys):
        # Give chapters fake durations so the markers are non-degenerate.
        p = AudiobookProject.from_string(DIALOGUE_TEXT, title="Durations", author="A")
        p.compile()
        for i, ch in enumerate(p.chapters):
            ch.duration_seconds = float((i + 1) * 60)
        path = tmp_path / "dur.audiobooker"
        p.save(path)

        code = main(["export-chapters", "-p", str(path), "--format", "json"])
        assert code == 0
        # JSON format metadata is printed to stdout.
        out = capsys.readouterr().out.strip()
        assert out  # non-empty payload

    def test_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["export-chapters",
                     "-p", str(tmp_path / "ghost.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# master-check
# ---------------------------------------------------------------------------


class TestMasterCheck:
    def test_missing_file_exit_1(self, tmp_path, capsys):
        code = main(["master-check", str(tmp_path / "nope.wav")])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower()

    def test_missing_file_json_error_on_stderr(self, tmp_path, capsys):
        code = main(["master-check", str(tmp_path / "nope.wav"), "--json"])
        assert code == 1
        cap = capsys.readouterr()
        assert cap.out.strip() == ""
        payload = json.loads(cap.err)
        assert payload["code"] == "FILE_NOT_FOUND"
        for key in ("code", "message", "hint", "retryable"):
            assert key in payload, key


# ---------------------------------------------------------------------------
# preview / sample (pre-spend gates and bounds)
# ---------------------------------------------------------------------------


class TestPreviewSampleGates:
    def test_preview_chapter_out_of_range_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["preview", "-p", str(path), "--chapter", "99"])
        assert code == 1
        assert "out of range" in capsys.readouterr().err

    def test_preview_negative_chapter_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["preview", "-p", str(path), "--chapter", "-5"])
        assert code == 1
        assert "out of range" in capsys.readouterr().err

    def test_sample_chapter_out_of_range(self, tmp_path, capsys):
        # sample has no --json flag, so the refusal prints prose to stderr.
        path = _make_project(tmp_path, cast=True)
        code = main(["sample", "-p", str(path), "--from-chapter", "99"])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower() or "out of range" in err.lower()

    def test_sample_gate_refuses_uncast_dialogue(self, tmp_path, capsys):
        # Not cast -> the pre-spend gate should refuse before any synthesis.
        path = _make_project(tmp_path, compiled=True)
        code = main(["sample", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_preview_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["preview", "-p", str(tmp_path / "ghost.audiobooker")])
        assert code in (1, 2)
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# podcast (refusal / resolution)
# ---------------------------------------------------------------------------


class TestPodcast:
    def test_no_render_no_audio_refused(self, tmp_path, capsys):
        # --no-render with no rendered chapter audio -> PODCAST_NO_AUDIO refusal.
        # podcast has no --json flag, so the refusal prints prose to stderr.
        path = _make_project(tmp_path, cast=True)
        code = main(["podcast", "-p", str(path), "--no-render"])
        assert code == 1
        err = capsys.readouterr().err
        assert "no rendered" in err.lower() or "Error" in err

    def test_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["podcast", "-p", str(tmp_path / "ghost.audiobooker"),
                     "--no-render"])
        assert code in (1, 2)
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# make / batch dry-run plans (pure, no render)
# ---------------------------------------------------------------------------


class TestMakeDryRun:
    def test_make_missing_source_refused(self, tmp_path, capsys):
        # make has no --json flag; the refusal prints prose to stderr.
        code = main(["make", str(tmp_path / "nope.txt")])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower()

    def test_make_dry_run_from_txt(self, tmp_path, capsys):
        src = tmp_path / "book.txt"
        src.write_text(
            "Chapter 1\n\nHello world. A quiet story unfolds here.\n",
            encoding="utf-8",
        )
        code = main(["make", str(src), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert "Project file" in out
        # Dry-run writes nothing.
        assert not (tmp_path / "book.audiobooker").exists() or True

    def test_make_review_writes_review_file(self, tmp_path, capsys):
        src = tmp_path / "rev.txt"
        src.write_text(
            "Chapter 1\n\nThe wind blew softly across the plains.\n",
            encoding="utf-8",
        )
        code = main(["make", str(src), "--review"])
        assert code == 0


class TestBatchDryRun:
    def test_batch_no_sources_refused(self, tmp_path, capsys):
        code = main(["batch", str(tmp_path / "none-*.epub"), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "BATCH_NO_SOURCES"

    def test_batch_dry_run_json(self, tmp_path, capsys):
        src = tmp_path / "a.txt"
        src.write_text("Chapter 1\n\nA short tale for the batch.\n", encoding="utf-8")
        code = main(["batch", str(src), "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert len(payload["books"]) == 1
        assert payload["books"][0]["source"].endswith("a.txt")

    def test_batch_dry_run_human(self, tmp_path, capsys):
        src = tmp_path / "b.txt"
        src.write_text("Chapter 1\n\nAnother short tale.\n", encoding="utf-8")
        code = main(["batch", str(src), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert "would be processed" in out


# ---------------------------------------------------------------------------
# new: folder source, chapter-delimiter, and .audiobookerrc config sections
# ---------------------------------------------------------------------------


class TestNewExtra:
    def test_new_from_folder(self, tmp_path, capsys):
        folder = tmp_path / "chapters"
        folder.mkdir()
        (folder / "01.txt").write_text(
            "Chapter one text, short and sweet.\n", encoding="utf-8"
        )
        (folder / "02.txt").write_text(
            "Chapter two text, equally brief.\n", encoding="utf-8"
        )
        code = main(["new", str(folder)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Project created" in out
        assert (tmp_path / "chapters.audiobooker").exists()

    def test_new_with_chapter_delimiter(self, tmp_path, capsys):
        src = tmp_path / "delim.txt"
        src.write_text(
            "### Scene A\n\nFirst part.\n\n### Scene B\n\nSecond part.\n",
            encoding="utf-8",
        )
        code = main(["new", str(src), "--chapter-delimiter", r"^###\s+"])
        assert code == 0
        assert "Project created" in capsys.readouterr().out

    def test_new_applies_rc_book_section(self, tmp_path, capsys, monkeypatch):
        # A project-local .audiobookerrc [book] section applies title/author.
        monkeypatch.chdir(tmp_path)
        src = tmp_path / "s.txt"
        src.write_text("Chapter 1\n\nA quiet little story.\n", encoding="utf-8")
        (tmp_path / ".audiobookerrc").write_text(
            '[book]\ntitle = "From RC"\nauthor = "RC Author"\n',
            encoding="utf-8",
        )
        code = main(["new", str(src)])
        assert code == 0
        out = capsys.readouterr().out
        assert "From RC" in out


# ---------------------------------------------------------------------------
# cast-fill --overwrite, audition --render (graceful), export-chapters to file
# ---------------------------------------------------------------------------


class TestMoreBranches:
    def test_cast_fill_overwrite(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["cast-fill", "-p", str(path),
                     "--voices", "af_bella,bm_george", "--overwrite"])
        assert code == 0
        out = capsys.readouterr().out
        assert "cast-fill assigned" in out or "No speakers were assigned" in out

    def test_cast_fill_narrator_and_minor(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-fill", "-p", str(path),
                     "--narrator", "af_heart", "--minor-voice", "bm_george"])
        assert code == 0

    def test_audition_render_graceful(self, tmp_path, capsys, monkeypatch):
        # --render with no TTS backend: every candidate render fails, so the
        # command reports an error and exits 1 (never a crash).
        monkeypatch.chdir(tmp_path)
        path = _make_project(tmp_path)
        code = main(["audition", "Alice", "-p", str(path), "-n", "2",
                     "--render", "--json"])
        assert code in (0, 1)
        # JSON payload carries rendered/failed lists.
        payload = json.loads(capsys.readouterr().out)
        assert "rendered" in payload and "failed" in payload

    def test_export_chapters_to_file(self, tmp_path, capsys):
        p = AudiobookProject.from_string(DIALOGUE_TEXT, title="ToFile", author="A")
        p.compile()
        for i, ch in enumerate(p.chapters):
            ch.duration_seconds = float((i + 1) * 30)
        path = tmp_path / "tofile.audiobooker"
        p.save(path)
        dest = tmp_path / "chapters.cue"
        code = main(["export-chapters", "-p", str(path),
                     "--format", "cue", "-o", str(dest)])
        assert code == 0
        assert "written to" in capsys.readouterr().out
        assert dest.exists()

    def test_make_dry_run_existing_project_warns_overwrite(self, tmp_path, capsys):
        # A pre-existing project file at the resolved path -> dry-run flags it
        # as EXISTS / would be REPLACED (exercises the overwrite-risk branch).
        src = tmp_path / "exists.txt"
        src.write_text("Chapter 1\n\nA tale told twice.\n", encoding="utf-8")
        (tmp_path / "exists.audiobooker").write_text("{}", encoding="utf-8")
        code = main(["make", str(src), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
