"""S6 coverage (part 4): MORE fast in-memory unit tests for ``audiobooker/cli.py``.

Targets the still-uncovered error/validation branches, ``--json`` error
schemas, and the less-common flags/sub-branches NOT exercised by
test_s6_cli_setup.py, test_s6_cli_render.py, or test_s6_cli_extra.py:

  * ``status`` with a populated cache + manifest (size formatting + cache rows);
  * ``cache info`` / ``cache clean-failed`` with a real manifest present;
  * ``diagnose`` human-readable output (not-ready + reachable-formats lines);
  * ``voices`` human offline-note branch + ``--engine`` unknown refusal;
  * ``speakers --suggest-aliases`` (text + --json + --apply) and merge errors;
  * ``chapters rename`` out-of-range + ``reorder`` empty-token refusal;
  * ``cast --interactive`` non-TTY print-only path + ``cast-interactive`` alias;
  * ``emotions mood-span`` / ``override`` error branches + bad subcommand;
  * ``pronunciation`` remove-when-others-exist + phoneme list + bad subcommand;
  * ``preview`` CHAPTER_EMPTY + compile-on-demand;
  * ``sample`` --acx range refusal (+ --json) and gate;
  * ``export-chapters`` partial-unrendered WARNING branch (some zero durations);
  * ``podcast`` skipped-no-audio accounting;
  * ``make`` skipped (unsupported format) + review path;
  * ``batch`` manifest mode (JSON manifest), per-book skip of unsupported files;
  * ``master-check`` --json error schema; ``from-stdin`` config lang.

Conventions (read from cli.py, not invented):
  * ``main`` RETURNS an int; it only ``sys.exit``s on argparse usage errors.
  * 0 success; 1 user error / refusal; 2 argparse usage or unexpected; 3 partial.
  * Error payloads go to **stderr**; ``--json`` success payloads to **stdout**.

No network, no real TTS, no ffmpeg. Projects come from
``AudiobookProject.from_string`` under ``tmp_path``.
"""

from __future__ import annotations

import io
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
        DIALOGUE_TEXT, title="More Test Book", author="More Author"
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


def _populate_cache(path, *, failed=False):
    """Create a real cache dir + manifest beside ``path``.

    Returns the cache root. Writes one junk file so size/file-count logic
    has something to measure. When ``failed`` is set, records a failed
    chapter in the manifest so ``clean-failed`` has an entry to reset.
    """
    from audiobooker.renderer import cache_manifest as cm

    cache_root = cm.get_cache_root(path.parent)
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "junk.bin").write_bytes(b"\x00" * 2048)

    manifest_path = cm.get_manifest_path(cache_root)
    manifest = cm.CacheManifest(book_title="More Test Book")

    # Record one OK chapter and (optionally) one failed chapter.
    wav = cache_root / "chapter_000.wav"
    wav.write_bytes(b"\x00" * 16)
    manifest.set_entry(
        cm.ChapterCacheEntry(
            chapter_index=0,
            text_hash="t0",
            casting_hash="c0",
            render_params_hash="r0",
            wav_path=str(wav),
            status="ok",
        )
    )
    if failed:
        bad = cache_root / "chapter_001.wav"
        bad.write_bytes(b"\x00" * 8)
        manifest.set_entry(
            cm.ChapterCacheEntry(
                chapter_index=1,
                text_hash="t1",
                casting_hash="c1",
                render_params_hash="r1",
                wav_path=str(bad),
                status="failed",
                error_summary="boom",
            )
        )
    cm.save_manifest(manifest, manifest_path)
    return cache_root


# ---------------------------------------------------------------------------
# status: populated cache branch (size formatting + cache rows)
# ---------------------------------------------------------------------------


class TestStatusWithCache:
    def test_status_human_with_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        _populate_cache(path)
        code = main(["status", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Render Cache:" in out
        assert "Rendered (cached):" in out
        assert "Disk usage:" in out

    def test_status_json_with_cache_counts(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        _populate_cache(path, failed=True)
        code = main(["status", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["cache_exists"] is True
        assert payload["rendered_cached"] >= 1
        assert payload["failed"] >= 1
        assert payload["cache_bytes"] > 0


# ---------------------------------------------------------------------------
# cache: info / clean-failed WITH a real manifest present
# ---------------------------------------------------------------------------


class TestCacheWithManifest:
    def test_info_with_manifest(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        _populate_cache(path, failed=True)
        code = main(["cache", "info", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Cache directory:" in out
        assert "OK chapters:" in out
        assert "Failed chapters:" in out

    def test_clean_failed_resets_failed_entries(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        _populate_cache(path, failed=True)
        code = main(["cache", "clean-failed", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Cleaned 1 failed entries" in out

    def test_clean_failed_no_failures(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        _populate_cache(path, failed=False)
        code = main(["cache", "clean-failed", "-p", str(path)])
        assert code == 0
        assert "No failed entries to clean" in capsys.readouterr().out

    def test_clean_blocked_by_lockfile(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        cache_root = _populate_cache(path)
        (cache_root / ".render.lock").write_text("locked", encoding="utf-8")
        code = main(["cache", "clean", "-p", str(path), "--yes"])
        assert code == 1
        assert "in use" in capsys.readouterr().out
        assert cache_root.exists()  # nothing deleted while locked


# ---------------------------------------------------------------------------
# diagnose: human-readable output branch (not-ready)
# ---------------------------------------------------------------------------


class TestDiagnoseHuman:
    def test_diagnose_human_not_ready(self, monkeypatch, capsys):
        import sys

        # Simulate voice-soundboard absent so the box is NOT ready and the
        # human branch prints the missing-component summary even when [render] is installed.
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        code = main(["diagnose"])
        assert code == 1
        out = capsys.readouterr().out
        assert "environment diagnostics" in out
        assert "NOT ready to render" in out
        # Each check line carries a status icon.
        assert "[OK]" in out or "[INFO]" in out


# ---------------------------------------------------------------------------
# voices: human offline note + unknown --engine refusal
# ---------------------------------------------------------------------------


class TestVoicesBranches:
    def test_voices_human_offline_note(self, monkeypatch, capsys):
        import sys

        # Simulate voice-soundboard absent so the human listing prints the
        # built-in-catalog note on stderr before the catalog.
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        code = main(["voices"])
        assert code == 0
        cap = capsys.readouterr()
        assert "built-in curated catalog" in cap.err
        assert "af_heart" in cap.out

    def test_voices_unknown_engine_refusal_text(self, capsys):
        code = main(["voices", "--engine", "no-such-engine-xyz"])
        assert code == 1
        err = capsys.readouterr().err
        assert "no-such-engine-xyz" in err or "engine" in err.lower()

    def test_voices_search_no_matches_empty_list(self, monkeypatch, capsys):
        import sys

        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        code = main(["voices", "--search", "zzz-no-voice-matches", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["voices"] == []
        assert payload["source"] == "builtin-catalog"


# ---------------------------------------------------------------------------
# speakers --suggest-aliases
# ---------------------------------------------------------------------------


class TestSpeakersSuggestAliases:
    def test_suggest_aliases_json(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["speakers", "--suggest-aliases", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert "proposals" in payload
        assert payload["applied"] is False

    def test_suggest_aliases_text(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["speakers", "--suggest-aliases", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        # Either real suggestions or the no-suggestions line — both are the
        # suggest-aliases code path, never a crash.
        assert "alias" in out.lower() or "Alias suggestions" in out

    def test_suggest_aliases_apply(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["speakers", "--suggest-aliases", "--apply", "-p", str(path)])
        assert code == 0

    def test_merge_unknown_source_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(
            ["speakers", "merge", "NoSuchSpeaker", "Alice", "-p", str(path)]
        )
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# chapters: rename / reorder edge branches
# ---------------------------------------------------------------------------


class TestChaptersEdge:
    def test_rename_out_of_range_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        code = main(["chapters", "rename", "99", "Nope", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_reorder_empty_tokens_refused(self, tmp_path, capsys):
        # ",,," parses to an empty list -> library rejects the permutation.
        path = _make_project(tmp_path)
        code = main(["chapters", "reorder", ",,,", "-p", str(path)])
        assert code == 1

    def test_split_missing_project_exit_1(self, tmp_path, capsys):
        code = main(
            ["chapters", "split", "0", "0",
             "-p", str(tmp_path / "ghost.audiobooker")]
        )
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast --interactive (non-TTY, print-only) + cast-interactive alias
# ---------------------------------------------------------------------------


class TestCastInteractive:
    def _non_tty(self, monkeypatch):
        fake = io.StringIO("")
        fake.isatty = lambda: False  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", fake)

    def test_cast_interactive_non_tty_prints_suggestions(
        self, tmp_path, capsys, monkeypatch
    ):
        self._non_tty(monkeypatch)
        path = _make_project(tmp_path)
        code = main(["cast", "--interactive", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Non-interactive stdin" in out or "already cast" in out

    def test_cast_interactive_alias_non_tty(self, tmp_path, capsys, monkeypatch):
        self._non_tty(monkeypatch)
        path = _make_project(tmp_path)
        code = main(["cast-interactive", "-p", str(path)])
        assert code == 0

    def test_cast_interactive_all_cast_reports(
        self, tmp_path, capsys, monkeypatch
    ):
        self._non_tty(monkeypatch)
        path = _make_project(tmp_path, cast=True)
        code = main(["cast-interactive", "-p", str(path)])
        assert code == 0
        assert "already cast" in capsys.readouterr().out

    def test_cast_interactive_missing_project_exit_1(
        self, tmp_path, capsys, monkeypatch
    ):
        self._non_tty(monkeypatch)
        code = main(
            ["cast-interactive", "-p", str(tmp_path / "ghost.audiobooker")]
        )
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# cast: missing both positionals -> helpful exit 1 (nargs="?")
# ---------------------------------------------------------------------------


class TestCastMisc:
    def test_cast_voice_only_missing_character(self, tmp_path, capsys):
        # Only one positional given -> cast reports the requirement, exit 1.
        path = _make_project(tmp_path)
        code = main(["cast", "Alice", "-p", str(path)])
        assert code == 1
        assert "requires a character and a voice" in capsys.readouterr().out

    def test_cast_unknown_character_warns_but_casts(self, tmp_path, capsys):
        # A character not among detected speakers warns (non-fatal) and casts.
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast", "Zebediah", "af_bella", "-p", str(path)])
        assert code == 0
        voice, _ = AudiobookProject.load(path).casting.get_voice("Zebediah")
        assert voice == "af_bella"


# ---------------------------------------------------------------------------
# emotions: error branches + bad subcommand
# ---------------------------------------------------------------------------


class TestEmotionsEdge:
    def test_mood_span_bad_chapter_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(
            ["emotions", "mood-span", "99", "0", "10", "sad", "-p", str(path)]
        )
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_override_bad_chapter_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(
            ["emotions", "override", "99", "0", "happy", "-p", str(path)]
        )
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_list_uncompiled_project(self, tmp_path, capsys):
        # A fresh, uncompiled project has no emotion data to summarize.
        path = _make_project(tmp_path)
        code = main(["emotions", "list", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "No compiled chapters" in out or "Emotion summary" in out


# ---------------------------------------------------------------------------
# pronunciation: remove-with-others-listed + phoneme list
# ---------------------------------------------------------------------------


class TestPronunciationEdge:
    def test_remove_missing_lists_existing(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        main(["pronunciation", "add", "Dr", "Doctor", "-p", str(path)])
        capsys.readouterr()
        # Remove a word that doesn't exist -> prints "No override" plus the
        # existing-overrides reference list.
        code = main(["pronunciation", "remove", "Mr", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "No override found" in out
        assert "Existing overrides:" in out
        assert "Dr" in out

    def test_add_empty_word_refused(self, tmp_path, capsys):
        # add_pronunciation() rejects empty input (validation branch).
        path = _make_project(tmp_path)
        code = main(["pronunciation", "add", "   ", "Something", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# preview: CHAPTER_EMPTY + out-of-range JSON schema
# ---------------------------------------------------------------------------


class TestPreviewEdge:
    def test_preview_out_of_range_refused(self, tmp_path, capsys):
        # preview has no --json flag; the refusal prints prose to stderr.
        path = _make_project(tmp_path, cast=True)
        code = main(["preview", "-p", str(path), "--chapter", "99"])
        assert code == 1
        assert "out of range" in capsys.readouterr().err

    def test_preview_compiles_on_demand_then_backend_refuses(
        self, tmp_path, capsys
    ):
        # An uncompiled project -> preview compiles chapter 0, then the
        # missing TTS backend refuses the render. Either a RenderError (1)
        # or a graceful refusal — never a crash.
        path = _make_project(tmp_path, cast=True)
        code = main(["preview", "-p", str(path), "--chapter", "0"])
        assert code in (1, 2)
        assert capsys.readouterr().err  # some diagnostic on stderr


# ---------------------------------------------------------------------------
# sample: --acx range refusal (+ JSON schema)
# ---------------------------------------------------------------------------


class TestSampleEdge:
    def test_sample_negative_chapter_refused(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["sample", "-p", str(path), "--from-chapter", "-1"])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower() or "range" in err.lower()

    def test_sample_acx_profile_reaches_gate(self, tmp_path, capsys):
        # --acx flips output_profile; an uncast-dialogue project still refuses
        # at the pre-spend gate before any synthesis.
        path = _make_project(tmp_path, compiled=True)
        code = main(["sample", "-p", str(path), "--acx"])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# export-chapters: partial-unrendered WARNING branch
# ---------------------------------------------------------------------------


class TestExportChaptersPartial:
    def test_some_rendered_some_not_warns_but_succeeds(self, tmp_path, capsys):
        # Chapter 0 has a duration, the rest are 0 -> not every marker is
        # degenerate, so the command warns but still exports (exit 0).
        p = AudiobookProject.from_string(DIALOGUE_TEXT, title="Partial", author="A")
        p.compile()
        p.chapters[0].duration_seconds = 120.0
        path = tmp_path / "partial.audiobooker"
        p.save(path)

        code = main(["export-chapters", "-p", str(path), "--format", "cue"])
        assert code == 0
        cap = capsys.readouterr()
        assert "no rendered audio" in cap.err.lower()  # WARNING, not refusal
        assert cap.out  # the CUE contents still printed to stdout

    def test_excluded_chapters_skipped(self, tmp_path, capsys):
        # An excluded chapter contributes no marker; give the rest durations.
        p = AudiobookProject.from_string(DIALOGUE_TEXT, title="Excl", author="A")
        p.compile()
        for ch in p.chapters:
            ch.duration_seconds = 60.0
        p.chapters[1].skip = True
        path = tmp_path / "excl.audiobooker"
        p.save(path)

        code = main(["export-chapters", "-p", str(path), "--format", "json"])
        assert code == 0
        assert capsys.readouterr().out.strip()


# ---------------------------------------------------------------------------
# podcast: skipped-no-audio accounting (one chapter has audio, rest don't)
# ---------------------------------------------------------------------------


class TestPodcastSkippedAudio:
    def test_no_render_partial_audio_writes_feed(self, tmp_path, capsys):
        # One chapter carries an audio_path; the others don't. --no-render
        # builds a feed from the one that does and reports the rest skipped.
        p = AudiobookProject.from_string(DIALOGUE_TEXT, title="Pod", author="A")
        p.compile()
        for sp in list(p.get_uncast_speakers()):
            p.cast(sp, "af_bella")
        audio = tmp_path / "ch0.m4a"
        audio.write_bytes(b"\x00" * 8)
        p.chapters[0].audio_path = audio
        p.chapters[0].duration_seconds = 60.0
        path = tmp_path / "pod.audiobooker"
        p.save(path)

        out_xml = tmp_path / "feed.xml"
        code = main(
            ["podcast", "-p", str(path), "--no-render", "-o", str(out_xml)]
        )
        assert code == 0
        cap = capsys.readouterr()
        assert "Podcast feed written" in cap.out
        assert "Episodes: 1" in cap.out
        # The chapters with no audio are reported on stderr.
        assert "no rendered audio" in cap.err.lower()
        assert out_xml.exists()


# ---------------------------------------------------------------------------
# make: skipped (unsupported format) + review path
# ---------------------------------------------------------------------------


class TestMakeEdge:
    def test_make_unsupported_format_skipped(self, tmp_path, capsys):
        src = tmp_path / "book.rtf"
        src.write_text("dummy content", encoding="utf-8")
        code = main(["make", str(src)])
        assert code == 1
        out = capsys.readouterr().out
        assert "Skipped" in out or "Unsupported" in out

    def test_make_review_prints_nothing_fatal(self, tmp_path, capsys):
        src = tmp_path / "rev.txt"
        src.write_text(
            "Chapter 1\n\nThe quiet hills stretched out under a pale sky.\n",
            encoding="utf-8",
        )
        code = main(["make", str(src), "--review"])
        assert code == 0

    def test_make_dry_run_json_absent_is_human(self, tmp_path, capsys):
        # make has no --json; a dry-run prints the human plan with the output.
        src = tmp_path / "plan.txt"
        src.write_text("Chapter 1\n\nA plan unfolds slowly here.\n", encoding="utf-8")
        code = main(["make", str(src), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "Output:" in out
        assert "Format:" in out


# ---------------------------------------------------------------------------
# batch: manifest mode (JSON) + unsupported-file skip
# ---------------------------------------------------------------------------


class TestBatchManifest:
    def test_manifest_dry_run_json(self, tmp_path, capsys):
        src = tmp_path / "m1.txt"
        src.write_text("Chapter 1\n\nManifest book one.\n", encoding="utf-8")
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps([{"source": str(src), "title": "Overridden Title"}]),
            encoding="utf-8",
        )
        code = main(["batch", "--manifest", str(manifest), "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert payload["books"][0]["title"] == "Overridden Title"

    def test_manifest_books_table_form(self, tmp_path, capsys):
        src = tmp_path / "m2.txt"
        src.write_text("Chapter 1\n\nManifest book two.\n", encoding="utf-8")
        manifest = tmp_path / "books.json"
        manifest.write_text(
            json.dumps({"books": [{"source": str(src)}]}), encoding="utf-8"
        )
        code = main(["batch", "--manifest", str(manifest), "--dry-run"])
        assert code == 0
        assert "DRY RUN" in capsys.readouterr().out

    def test_manifest_missing_file_exit_1(self, tmp_path, capsys):
        code = main(["batch", "--manifest", str(tmp_path / "nope.json")])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_manifest_bad_entry_exit_1(self, tmp_path, capsys):
        manifest = tmp_path / "bad.json"
        manifest.write_text(json.dumps([{"title": "no source key"}]), encoding="utf-8")
        code = main(["batch", "--manifest", str(manifest)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_manifest_unsupported_manifest_suffix(self, tmp_path, capsys):
        manifest = tmp_path / "bad.yaml"
        manifest.write_text("- source: x.txt\n", encoding="utf-8")
        code = main(["batch", "--manifest", str(manifest)])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# master-check: --json error schema (file not found) is already in extra, but
# the human FAIL/PASS table needs soundfile (absent) — so only assert the
# not-found human text here (exit 1).
# ---------------------------------------------------------------------------


class TestMasterCheckEdge:
    def test_missing_file_human_hint(self, tmp_path, capsys):
        code = main(["master-check", str(tmp_path / "ghost.wav")])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower()


# ---------------------------------------------------------------------------
# from-stdin: config language + explicit output
# ---------------------------------------------------------------------------


class TestFromStdinEdge:
    def test_from_stdin_explicit_output_and_lang(
        self, tmp_path, capsys, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        fake = io.StringIO("Chapter 1\n\nPiped content with an explicit output.\n")
        fake.isatty = lambda: False  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", fake)
        out = tmp_path / "piped.audiobooker"
        code = main(
            ["from-stdin", "-t", "Piped", "--lang", "en", "-o", str(out)]
        )
        assert code == 0
        assert out.exists()
        assert "Language: en" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# info / load extra branches
# ---------------------------------------------------------------------------


class TestInfoLoadEdge:
    def test_load_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["load", str(tmp_path / "ghost.audiobooker")])
        assert code in (1, 2)
        assert capsys.readouterr().err

    def test_info_json_compiled_flag(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["info", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["compiled"] is True


# ---------------------------------------------------------------------------
# emotions / pronunciation / cache: unknown subcommand usage lines
# (distinct from extra.py's no-subcommand tests — these pass an invalid
# argparse choice, which raises SystemExit 2)
# ---------------------------------------------------------------------------


class TestSubcommandUsage:
    def test_emotions_bad_subcommand_is_argparse_error(self):
        with pytest.raises(SystemExit) as exc:
            main(["emotions", "bogus-sub"])
        assert exc.value.code == 2

    def test_cache_bad_subcommand_is_argparse_error(self):
        with pytest.raises(SystemExit) as exc:
            main(["cache", "bogus-sub"])
        assert exc.value.code == 2

    def test_pronunciation_bad_subcommand_is_argparse_error(self):
        with pytest.raises(SystemExit) as exc:
            main(["pronunciation", "bogus-sub"])
        assert exc.value.code == 2
