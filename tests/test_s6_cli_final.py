"""S6 coverage (part 5): FINAL batch of fast in-memory unit tests for
``audiobooker/cli.py``.

Targets still-uncovered lines NOT exercised by test_s6_cli_setup.py,
test_s6_cli_render.py, test_s6_cli_extra.py, or test_s6_cli_more.py:

  * notification quoting/sanitizing helpers (``_sanitize_notification_text``,
    ``_ps_single_quote``, ``_osascript_double_quote``, ``_send_notification``);
  * partial-render message builder (``_partial_render_message``) and
    ``_print_render_failure`` with a fabricated RenderError summary;
  * manifest loading (``_load_manifest``) format/shape error branches and the
    per-book override applier (``_apply_book_overrides``);
  * ``_resolve_project_path`` / ``_project_at_risk`` / voice-pool parsing;
  * command-level branches: info -v casting, load human output, chapters
    list/rename/merge/split/exclude/include/reorder success, speakers list
    (text + --json), speakers merge (text + --json), cast-suggest (text +
    --json), cast-apply dry-run text, cast-export/import csv, cast-preset
    save/list/apply/delete, cast-fill with pools, emotions list/override/
    mood-span/presets, pronunciation add/remove/list/import/export, report
    (text + --json), compile dry-run/full/--json, status no-cache, voices
    offline & filters, diagnose --json, batch no-sources refusal, podcast
    no-audio refusal, export-chapters all-unrendered refusal, preview/sample
    out-of-range, from-stdin empty, review-import missing file.

Conventions (read from cli.py, not invented):
  * ``main`` RETURNS an int; it only ``sys.exit``s on argparse usage errors.
  * 0 success; 1 user error / refusal; 2 unexpected; 3 partial.
  * Error payloads go to **stderr**; ``--json`` success payloads to **stdout**.

No network, no real TTS, no ffmpeg. Projects come from
``AudiobookProject.from_string`` under ``tmp_path``.
"""

from __future__ import annotations

import io
import json

import pytest

from audiobooker import cli
from audiobooker.cli import main
from audiobooker.project import AudiobookProject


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
        DIALOGUE_TEXT, title="Final Test Book", author="Final Author"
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
# Notification helpers (pure string functions — no shell is spawned)
# ---------------------------------------------------------------------------

class TestNotificationHelpers:
    def test_sanitize_strips_control_characters(self):
        dirty = "Hello\nWorld\r\tTitle\x00"
        clean = cli._sanitize_notification_text(dirty)
        assert "\n" not in clean and "\r" not in clean
        assert "\x00" not in clean and "\t" not in clean
        assert "HelloWorldTitle" in clean.replace(" ", "")

    def test_sanitize_keeps_printable_spaces(self):
        assert cli._sanitize_notification_text("A B") == "A B"

    def test_ps_single_quote_wraps_and_doubles_quotes(self):
        out = cli._ps_single_quote("it's a title")
        assert out.startswith("'") and out.endswith("'")
        # embedded single quote is doubled
        assert "it''s" in out

    def test_ps_single_quote_strips_newlines(self):
        out = cli._ps_single_quote("a\nb")
        assert "\n" not in out
        assert out == "'ab'"

    def test_osascript_double_quote_escapes(self):
        out = cli._osascript_double_quote('say "hi"\\now')
        assert out.startswith('"') and out.endswith('"')
        assert '\\"' in out  # double quote escaped
        assert "\\\\" in out  # backslash escaped

    def test_send_notification_is_best_effort_no_raise(self, monkeypatch):
        # Force every backend path to be unavailable so the function falls
        # through to silent failure without spawning a real notifier.
        import subprocess as _sp

        def _boom(*a, **k):
            raise FileNotFoundError("no such tool")

        monkeypatch.setattr(_sp, "run", _boom)
        monkeypatch.setattr(cli.sys, "platform", "win32")
        # Must not raise regardless of platform backend availability.
        cli._send_notification("A title", "A message")

    def test_send_notification_truncates_long_message(self, monkeypatch):
        import subprocess as _sp

        captured = {}

        def _run(cmd, *a, **k):
            captured["cmd"] = cmd

            class _R:
                returncode = 0
            return _R()

        monkeypatch.setattr(_sp, "run", _run)
        monkeypatch.setattr(cli.sys, "platform", "win32")
        cli._send_notification("t", "x" * 500)
        # Message is capped at 200 chars before quoting; the command string
        # must not contain the full 500-char payload.
        joined = " ".join(str(c) for c in captured.get("cmd", []))
        assert "x" * 500 not in joined


# ---------------------------------------------------------------------------
# Partial-render message builder + _print_render_failure
# ---------------------------------------------------------------------------

class _FakeSummary:
    def __init__(self, **kw):
        self.missing_chapters = kw.get("missing_chapters", [])
        self.failed = kw.get("failed", 0)
        self.total = kw.get("total", 0)
        self.failed_chapters = kw.get("failed_chapters", [])
        self.rendered = kw.get("rendered", 0)
        self.skipped_cached = kw.get("skipped_cached", 0)
        self.cache_dir = kw.get("cache_dir", None)
        self.manifest_path = kw.get("manifest_path", None)


class TestPartialRenderMessage:
    def test_missing_chapters_named_with_total(self):
        msg = cli._partial_render_message(
            _FakeSummary(missing_chapters=[2, 3], total=5)
        )
        assert "2 chapter(s) dropped" in msg
        assert "indices: 2, 3" in msg
        assert "3 of 5 chapters" in msg

    def test_failed_only_without_total(self):
        msg = cli._partial_render_message(_FakeSummary(failed=1))
        assert "1 chapter(s) failed to render" in msg
        assert msg.startswith("PARTIAL render")

    def test_empty_summary_generic_detail(self):
        msg = cli._partial_render_message(_FakeSummary())
        assert "some chapters are missing" in msg


class _FakeRenderError(Exception):
    def __init__(self, msg, summary=None, hint=None):
        super().__init__(msg)
        self.summary = summary
        if hint is not None:
            self.hint = hint


class TestPrintRenderFailure:
    def test_no_summary_just_prints_header(self, capsys):
        cli._print_render_failure(_FakeRenderError("boom", summary=None))
        err = capsys.readouterr().err
        assert "Render failed: boom" in err

    def test_with_summary_and_failed_chapters(self, capsys):
        summary = _FakeSummary(
            failed_chapters=[{"index": 1, "title": "Ch1", "error": "bad"}],
            rendered=2,
            skipped_cached=1,
            failed=1,
            total=4,
        )
        cli._print_render_failure(_FakeRenderError("kaput", summary=summary))
        err = capsys.readouterr().err
        assert "Failed chapters:" in err
        assert "Chapter 1: Ch1" in err
        assert "2 rendered" in err and "1 failed" in err
        # No hint attribute -> generic resume lines
        assert "To resume" in err

    def test_with_hint_prefers_structured_hint(self, capsys):
        summary = _FakeSummary(rendered=0, failed=0, total=1)
        err_obj = _FakeRenderError("x", summary=summary, hint="use --from-chapter 2")
        cli._print_render_failure(err_obj)
        err = capsys.readouterr().err
        assert "Hint: use --from-chapter 2" in err
        assert "To resume: audiobooker render" not in err


# ---------------------------------------------------------------------------
# Manifest loading + per-book overrides
# ---------------------------------------------------------------------------

class TestLoadManifest:
    def test_missing_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            cli._load_manifest(tmp_path / "nope.json")

    def test_unsupported_suffix_raises_valueerror(self, tmp_path):
        bad = tmp_path / "m.yaml"
        bad.write_text("x: 1", encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported manifest format"):
            cli._load_manifest(bad)

    def test_json_list_form(self, tmp_path):
        m = tmp_path / "m.json"
        m.write_text(json.dumps([{"source": "a.epub"}]), encoding="utf-8")
        out = cli._load_manifest(m)
        assert out == [{"source": "a.epub"}]

    def test_json_books_table_form(self, tmp_path):
        m = tmp_path / "m.json"
        m.write_text(
            json.dumps({"books": [{"source": "b.epub", "title": "B"}]}),
            encoding="utf-8",
        )
        out = cli._load_manifest(m)
        assert out[0]["title"] == "B"

    def test_json_bad_shape_raises(self, tmp_path):
        m = tmp_path / "m.json"
        m.write_text(json.dumps({"not_books": 1}), encoding="utf-8")
        with pytest.raises(ValueError, match="list of book entries"):
            cli._load_manifest(m)

    def test_json_entry_missing_source_raises(self, tmp_path):
        m = tmp_path / "m.json"
        m.write_text(json.dumps([{"title": "no source"}]), encoding="utf-8")
        with pytest.raises(ValueError, match="'source' key"):
            cli._load_manifest(m)

    def test_malformed_json_raises_valueerror(self, tmp_path):
        m = tmp_path / "m.json"
        m.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(ValueError, match="Could not parse JSON"):
            cli._load_manifest(m)


class TestApplyBookOverrides:
    def test_empty_overrides_noop(self, tmp_path):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        before = project.title
        cli._apply_book_overrides(project, {}, base_dir=tmp_path)
        assert project.title == before

    def test_title_author_meta_fields(self, tmp_path):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        cli._apply_book_overrides(
            project,
            {
                "title": "New Title",
                "author": "New Author",
                "genre": "Fantasy",
                "series": "My Series",
                "series_index": 2,
                "year": 2020,
                "narrator": "Jane",
            },
            base_dir=tmp_path,
        )
        assert project.title == "New Title"
        assert project.author == "New Author"
        assert project.metadata.genre == "Fantasy"
        assert project.metadata.series == "My Series"
        assert project.metadata.series_index == 2
        assert project.metadata.year == 2020
        assert project.metadata.narrator_name == "Jane"

    def test_non_integer_series_index_warns(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        cli._apply_book_overrides(
            project, {"series_index": "two"}, base_dir=tmp_path
        )
        assert "non-integer series_index" in capsys.readouterr().err

    def test_non_integer_year_warns(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        cli._apply_book_overrides(project, {"year": "soon"}, base_dir=tmp_path)
        assert "non-integer year" in capsys.readouterr().err

    def test_missing_cover_warns(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        cli._apply_book_overrides(
            project, {"cover": "ghost.png"}, base_dir=tmp_path
        )
        assert "cover art not found" in capsys.readouterr().err

    def test_missing_cast_file_warns(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        project = AudiobookProject.load(path)
        cli._apply_book_overrides(
            project, {"cast": "ghost_cast.json"}, base_dir=tmp_path
        )
        assert "could not import casting" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

class TestSmallHelpers:
    def test_resolve_project_path_for_file(self, tmp_path):
        src = tmp_path / "book.epub"
        src.write_text("x", encoding="utf-8")
        out = cli._resolve_project_path(src)
        assert out.name == "book.audiobooker"

    def test_resolve_project_path_for_directory(self, tmp_path):
        d = tmp_path / "chapters"
        d.mkdir()
        out = cli._resolve_project_path(d)
        assert out.name == "chapters.audiobooker"
        assert out.parent == tmp_path

    def test_project_at_risk_reads_counts(self, tmp_path):
        path = _make_project(tmp_path, cast=True)
        desc = cli._project_at_risk(path)
        assert "cast voice(s)" in desc
        assert "chapter(s)" in desc

    def test_project_at_risk_unreadable(self, tmp_path):
        bad = tmp_path / "bad.audiobooker"
        bad.write_text("not json at all {", encoding="utf-8")
        desc = cli._project_at_risk(bad)
        assert "unreadable" in desc

    def test_parse_voice_pool_splits_and_strips(self):
        assert cli._parse_voice_pool(" a , b ,, c ") == ["a", "b", "c"]
        assert cli._parse_voice_pool(None) == []
        assert cli._parse_voice_pool("") == []

    def test_voice_display_shapes(self):
        assert cli._voice_display("af_bella") == ("af_bella", "")
        assert cli._voice_display(("id1", "desc1")) == ("id1", "desc1")
        vid, desc = cli._voice_display({"voice_id": "v", "description": "d"})
        assert (vid, desc) == ("v", "d")

    def test_alias_proposal_parts_dict_and_str(self):
        alias, score = cli._alias_proposal_parts({"alias": "Bob", "score": 0.5})
        assert alias == "Bob" and score == 0.5
        alias2, score2 = cli._alias_proposal_parts("Carol")
        assert alias2 == "Carol" and score2 is None

    def test_import_optional_known_module(self):
        assert cli._import_optional("json") is True
        assert cli._import_optional("totally_not_a_module_xyz") is False


# ---------------------------------------------------------------------------
# info -v, load human output
# ---------------------------------------------------------------------------

class TestInfoLoadHuman:
    def test_info_verbose_lists_casting(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        assert main(["info", "-p", str(path), "-v"]) == 0
        out = capsys.readouterr().out
        assert "Casting:" in out
        assert "af_bella" in out

    def test_load_human_prints_loaded_path(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["load", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Loaded project:" in out
        assert "Final Test Book" in out

    def test_load_missing_project_exit_1(self, tmp_path, capsys):
        assert main(["load", str(tmp_path / "ghost.audiobooker")]) == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# chapters list + edits (success branches)
# ---------------------------------------------------------------------------

class TestChaptersSuccess:
    def test_list_human_shows_index_legend(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Chapters in Final Test Book" in out
        assert "0-based" in out and "1-based" in out

    def test_list_json_schema(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["title"] == "Final Test Book"
        assert len(data["chapters"]) == 3
        assert "index" in data["chapters"][0] and "number" in data["chapters"][0]

    def test_rename_success(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "rename", "0", "Opening", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Renamed chapter" in out and "Opening" in out

    def test_merge_success(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "merge", "0", "1", "-p", str(path)]) == 0
        assert "Merged chapters" in capsys.readouterr().out

    def test_split_out_of_range_paragraph_exit_1(self, tmp_path, capsys):
        # Single-paragraph chapters cannot be split at paragraph 0; the
        # ValueError is reported as a user error (exit 1).
        path = _make_project(tmp_path)
        assert main(["chapters", "split", "0", "0", "-p", str(path)]) == 1
        assert capsys.readouterr().err

    def test_exclude_then_include(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "exclude", "2", "-p", str(path)]) == 0
        assert "Excluded chapter" in capsys.readouterr().out
        assert main(["chapters", "include", "2", "-p", str(path)]) == 0
        assert "Included chapter" in capsys.readouterr().out

    def test_reorder_success(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["chapters", "reorder", "2,1,0", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Reordered 3 chapters" in out


# ---------------------------------------------------------------------------
# speakers list + merge (text & json)
# ---------------------------------------------------------------------------

class TestSpeakersListMerge:
    def test_list_human(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["speakers", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Speakers in Final Test Book" in out

    def test_list_json(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["speakers", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["title"] == "Final Test Book"
        assert isinstance(data["speakers"], list)

    def test_merge_text(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["speakers", "merge", "Bob", "Alice", "-p", str(path)])
        assert code == 0
        assert "fold 'Bob' into 'Alice'" in capsys.readouterr().out

    def test_merge_json(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["speakers", "merge", "Bob", "Alice", "-p", str(path), "--json"])
        assert code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["source"] == "Bob"
        # target is the kept character's canonical (normalized) name
        assert data["target"].lower() == "alice"


# ---------------------------------------------------------------------------
# cast-suggest / cast-apply success branches
# ---------------------------------------------------------------------------

class TestCastSuggestApply:
    def test_suggest_text(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["cast-suggest", "-p", str(path)]) == 0
        assert "Voice suggestions for" in capsys.readouterr().out

    def test_suggest_json_schema(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["cast-suggest", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert "suggestions" in data
        assert data["title"] == "Final Test Book"

    def test_apply_dry_run_text(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-apply", "-p", str(path), "--auto", "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert "would be applied" in out

    def test_apply_applies_text(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-apply", "-p", str(path), "--auto"])
        assert code == 0
        assert "Applied" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# cast-export / cast-import csv + roundtrip
# ---------------------------------------------------------------------------

class TestCastExportImportCsv:
    def test_export_csv_then_import(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        dest = tmp_path / "cast.csv"
        assert main(["cast-export", str(dest), "-p", str(path), "--format", "csv"]) == 0
        out = capsys.readouterr().out
        assert "csv" in out
        assert dest.exists()

        path2 = _make_project(tmp_path, compiled=True, name="book2.audiobooker")
        assert main(["cast-import", str(dest), "-p", str(path2), "--format", "csv"]) == 0
        assert "Imported casting table" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# cast-preset lifecycle (save/list/apply/delete)
# ---------------------------------------------------------------------------

@pytest.fixture
def preset_dir(tmp_path, monkeypatch):
    from audiobooker.casting import presets as cast_presets

    d = tmp_path / "presets"
    d.mkdir()
    monkeypatch.setattr(cast_presets, "preset_dir", lambda: d)
    return d


class TestCastPresetLifecycle:
    def test_full_cycle(self, tmp_path, capsys, preset_dir):
        src = _make_project(tmp_path, cast=True, name="src.audiobooker")
        assert main(["cast-preset", "save", "myset", "-p", str(src)]) == 0
        assert "Saved preset 'myset'" in capsys.readouterr().out

        assert main(["cast-preset", "list"]) == 0
        assert "myset" in capsys.readouterr().out

        target = _make_project(tmp_path, compiled=True, name="target.audiobooker")
        assert main(["cast-preset", "apply", "myset", "-p", str(target)]) == 0
        assert "Applied preset 'myset'" in capsys.readouterr().out

        assert main(["cast-preset", "delete", "myset"]) == 0
        assert "Deleted preset 'myset'" in capsys.readouterr().out

    def test_list_json(self, capsys, preset_dir):
        assert main(["cast-preset", "list", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["presets"] == []

    def test_no_subcommand_usage_exit_1(self, capsys):
        assert main(["cast-preset"]) == 1
        assert "Usage" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# cast-fill with explicit pool
# ---------------------------------------------------------------------------

class TestCastFill:
    def test_fill_with_voices_pool(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["cast-fill", "-p", str(path), "--voices", "af_bella,am_eric"])
        assert code == 0
        assert "cast-fill assigned" in capsys.readouterr().out

    def test_fill_no_pool_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["cast-fill", "-p", str(path)]) == 1
        assert "explicit voice pool" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# emotions list/override/mood-span/presets
# ---------------------------------------------------------------------------

class TestEmotions:
    def test_no_subcommand_usage_exit_1(self, capsys):
        assert main(["emotions"]) == 1
        assert "Usage" in capsys.readouterr().out

    def test_presets_human(self, capsys):
        assert main(["emotions", "presets"]) == 0
        out = capsys.readouterr().out
        assert "Emotion preset packs" in out
        assert "Known emotion vocabulary" in out

    def test_presets_json(self, capsys):
        assert main(["emotions", "presets", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert "presets" in data and "emotions" in data

    def test_list_after_compile(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["emotions", "list", "-p", str(path)]) == 0
        assert "Emotion summary" in capsys.readouterr().out

    def test_override_success(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["emotions", "override", "0", "0", "happy", "-p", str(path)]) == 0
        assert "Set emotion to 'happy'" in capsys.readouterr().out

    def test_mood_span_success(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["emotions", "mood-span", "0", "0", "15", "sad", "-p", str(path)])
        assert code == 0
        assert "Applied mood 'sad'" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# pronunciation add/remove/list/import/export
# ---------------------------------------------------------------------------

class TestPronunciation:
    def test_no_subcommand_usage_exit_1(self, capsys):
        assert main(["pronunciation"]) == 1
        assert "Usage" in capsys.readouterr().out

    def test_add_list_remove(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["pronunciation", "add", "Dr", "Doctor", "-p", str(path)]) == 0
        assert "Added pronunciation override" in capsys.readouterr().out

        assert main(["pronunciation", "list", "-p", str(path)]) == 0
        assert "Dr" in capsys.readouterr().out

        assert main(["pronunciation", "remove", "Dr", "-p", str(path)]) == 0
        assert "Removed pronunciation override" in capsys.readouterr().out

    def test_list_empty(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["pronunciation", "list", "-p", str(path)]) == 0
        assert "No pronunciation overrides" in capsys.readouterr().out

    def test_export_then_import_roundtrip(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        main(["pronunciation", "add", "Ln", "Lane", "-p", str(path)])
        capsys.readouterr()
        lex = tmp_path / "lex.json"
        assert main(["pronunciation", "export", str(lex), "-p", str(path)]) == 0
        assert "Exported" in capsys.readouterr().out

        path2 = _make_project(tmp_path, name="book2.audiobooker")
        assert main(["pronunciation", "import", str(lex), "-p", str(path2)]) == 0
        assert "Imported lexicon" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# report (text + json)
# ---------------------------------------------------------------------------

class TestReport:
    def test_report_human(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["report", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Compile report for" in out
        assert "Total utterances" in out

    def test_report_json(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["report", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert "total_utterances" in data

    def test_report_compiles_on_demand(self, tmp_path, capsys):
        path = _make_project(tmp_path)  # not compiled
        assert main(["report", "-p", str(path)]) == 0
        assert "Compiling to generate report" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# compile full + dry-run + json
# ---------------------------------------------------------------------------

class TestCompile:
    def test_compile_full_human(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["compile", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Compiled" in out

    def test_compile_json(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["compile", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["title"] == "Final Test Book"
        assert "utterances" in data

    def test_compile_dry_run_table(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["compile", "-p", str(path), "--dry-run"]) == 0
        assert "DRY RUN" in capsys.readouterr().out

    def test_compile_dry_run_json(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["compile", "-p", str(path), "--dry-run", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["dry_run"] is True


# ---------------------------------------------------------------------------
# status no-cache branch
# ---------------------------------------------------------------------------

class TestStatusNoCache:
    def test_status_human_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["status", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Project: Final Test Book" in out
        assert "Cache: not created yet" in out

    def test_status_json_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["status", "-p", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["cache_exists"] is False
        assert data["chapters"] == 3


# ---------------------------------------------------------------------------
# cache no-subcommand + info no-cache
# ---------------------------------------------------------------------------

class TestCacheEdges:
    def test_no_subcommand_usage_exit_1(self, capsys):
        assert main(["cache"]) == 1
        assert "Usage" in capsys.readouterr().out

    def test_info_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["cache", "info", "-p", str(path)]) == 0
        assert "No cache directory found" in capsys.readouterr().out

    def test_clean_no_cache(self, tmp_path, capsys):
        path = _make_project(tmp_path)
        assert main(["cache", "clean", "-p", str(path)]) == 0
        assert "No cache to clean" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# diagnose --json
# ---------------------------------------------------------------------------

class TestDiagnoseJson:
    def test_diagnose_json_schema(self, capsys):
        # Returns 0 only if ready; on CI without a voice engine it is 1.
        code = main(["diagnose", "--json"])
        assert code in (0, 1)
        data = json.loads(capsys.readouterr().out)
        assert "checks" in data
        assert "ready" in data
        assert "reachable_formats" in data
        names = {c["check"] for c in data["checks"]}
        assert "python_version" in names
        assert "ffmpeg" in names


# ---------------------------------------------------------------------------
# refusals: batch / podcast / export-chapters / preview / sample / from-stdin
# ---------------------------------------------------------------------------

class TestRefusals:
    def test_batch_no_sources_refusal(self, tmp_path, capsys):
        # No files match -> BATCH_NO_SOURCES refusal, exit 1.
        assert main(["batch", str(tmp_path / "nope-*.epub")]) == 1
        assert "found no" in capsys.readouterr().err.lower()

    def test_batch_no_sources_json_schema(self, tmp_path, capsys):
        code = main(["batch", str(tmp_path / "nope-*.epub"), "--json"])
        assert code == 1
        data = json.loads(capsys.readouterr().err)
        assert data["code"] == "BATCH_NO_SOURCES"

    def test_podcast_no_render_no_audio_refusal(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["podcast", "-p", str(path), "--no-render"])
        assert code == 1
        assert "no rendered" in capsys.readouterr().err.lower()

    def test_export_chapters_all_unrendered_refusal(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["export-chapters", "-p", str(path), "--format", "cue"])
        assert code == 1
        err = capsys.readouterr().err
        assert "no chapter has rendered audio" in err

    def test_preview_out_of_range_refused(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        assert main(["preview", "-p", str(path), "--chapter", "99"]) == 1
        assert capsys.readouterr().err  # some error text printed

    def test_sample_out_of_range_refused(self, tmp_path, capsys):
        path = _make_project(tmp_path, cast=True)
        code = main(["sample", "-p", str(path), "--from-chapter", "99"])
        assert code == 1
        err = capsys.readouterr().err
        assert "not found" in err and "99" in err

    def test_from_stdin_empty_input_exit_1(self, tmp_path, capsys, monkeypatch):
        monkeypatch.setattr(cli.sys, "stdin", io.StringIO("   \n"))
        # StringIO.isatty() returns False, so we pass the tty guard and hit
        # the empty-text guard.
        code = main(["from-stdin", "--title", "Empty"])
        assert code == 1
        assert "stdin was empty" in capsys.readouterr().err

    def test_review_import_missing_file_exit_1(self, tmp_path, capsys):
        path = _make_project(tmp_path, compiled=True)
        code = main(["review-import", str(tmp_path / "ghost.txt"), "-p", str(path)])
        assert code == 1
        assert "Review file not found" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# voices filters + offline note
# ---------------------------------------------------------------------------

class TestVoices:
    def test_voices_gender_filter_json(self, capsys):
        assert main(["voices", "-g", "female", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["voices"]
        for v in data["voices"]:
            vid = v["voice_id"]
            assert vid.startswith(
                ("af_", "bf_", "jf_", "zf_", "ef_", "ff_", "hf_", "if_", "pf_")
            )

    def test_voices_search_no_match_empty(self, capsys):
        assert main(["voices", "--search", "zzz-no-match", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert data["voices"] == []

    def test_voices_human_lists(self, capsys):
        assert main(["voices"]) == 0
        assert "Available voices" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# master-check missing file --json schema
# ---------------------------------------------------------------------------

class TestMasterCheckMissing:
    def test_missing_file_json_schema(self, tmp_path, capsys):
        code = main(["master-check", str(tmp_path / "ghost.wav"), "--json"])
        assert code == 1
        data = json.loads(capsys.readouterr().err)
        assert data["code"] == "FILE_NOT_FOUND"
