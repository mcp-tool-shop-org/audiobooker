"""S6 coverage: fast, in-memory unit tests for ``audiobooker/cli.py``.

Exercises the *setup-style* command surface — new, cast, compile, voices,
chapters, speakers, info/load, review-export, from-stdin, status, diagnose,
report, cast-suggest — and the structured error/exit-code/JSON conventions
they share. No network, no real TTS, no ffmpeg: every project comes from
``AudiobookProject.from_string`` / small text files under ``tmp_path``.

Exit-code convention (read from cli.py, not invented):
  * 0  success
  * 1  USER_ERROR_TYPES (bad input / missing file / refusal via ``_refuse``)
  * 2  argparse usage error, OR an unexpected exception caught by ``main``
  * ``main`` RETURNS the int; it does not ``sys.exit`` except on argparse.
Errors go to **stderr**; ``--json`` payloads go to **stdout**.
"""

from __future__ import annotations

import json

import pytest

from audiobooker.cli import main
from audiobooker.project import AudiobookProject


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

SIMPLE_TEXT = (
    "Chapter 1: The Beginning\n\n"
    "The morning sun peeked through the curtains. "
    '"Good morning," said Alice cheerfully. '
    '"Hello there," Bob replied with a smile.\n\n'
    "Chapter 2: The Middle\n\n"
    "Later that afternoon, the two met again. "
    '"Did you finish the report?" Alice asked. '
    '"Almost done," said Bob.'
)


def _save_project(tmp_path, *, compile_it=False, name="book.audiobooker"):
    """Create and save a 2-chapter project; return its path."""
    project = AudiobookProject.from_string(
        SIMPLE_TEXT, title="Setup Test Book", author="Test Author"
    )
    if compile_it:
        project.cast("narrator", "af_heart")
        project.cast("Alice", "af_bella")
        project.cast("Bob", "bm_george")
        project.compile()
    path = tmp_path / name
    project.save(path)
    return path


def _run(args):
    """Invoke main(); return (code, out, err). argparse SystemExit re-raises."""
    return main(args)


# ---------------------------------------------------------------------------
# Parser / usage errors (argparse -> exit 2)
# ---------------------------------------------------------------------------

class TestUsageErrors:
    def test_no_command_prints_help_zero(self, capsys):
        assert main([]) == 0
        assert "usage" in capsys.readouterr().out.lower()

    def test_unknown_command_exits_2(self):
        with pytest.raises(SystemExit) as exc:
            main(["definitely-not-a-command"])
        assert exc.value.code == 2

    def test_new_missing_required_positional_exits_2(self):
        with pytest.raises(SystemExit) as exc:
            main(["new"])
        assert exc.value.code == 2

    def test_compile_bad_emotion_preset_choice_exits_2(self):
        with pytest.raises(SystemExit) as exc:
            main(["compile", "--emotion-preset", "bogus"])
        assert exc.value.code == 2

    @pytest.mark.parametrize(
        "cmd",
        ["new", "cast", "compile", "voices", "chapters", "speakers",
         "info", "status", "diagnose", "review-export", "from-stdin", "report"],
    )
    def test_subcommand_help_exits_0(self, cmd, capsys):
        with pytest.raises(SystemExit) as exc:
            main([cmd, "--help"])
        assert exc.value.code == 0
        assert cmd in capsys.readouterr().out


# ---------------------------------------------------------------------------
# new (scaffold)
# ---------------------------------------------------------------------------

class TestNew:
    def test_new_from_txt_creates_project(self, tmp_path, capsys):
        src = tmp_path / "mybook.txt"
        src.write_text(
            "Chapter 1\n\nHello world. This is a story.\n", encoding="utf-8"
        )
        code = main(["new", str(src)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Project created" in out
        assert (src.with_suffix(".audiobooker")).exists()

    def test_new_explicit_output_path(self, tmp_path):
        src = tmp_path / "s.txt"
        src.write_text("Chapter 1\n\nText here.\n", encoding="utf-8")
        out = tmp_path / "custom.audiobooker"
        assert main(["new", str(src), "-o", str(out)]) == 0
        assert out.exists()

    def test_new_missing_source_exit_1(self, tmp_path, capsys):
        missing = tmp_path / "nope" / "book.txt"
        assert main(["new", str(missing)]) == 1
        err = capsys.readouterr().err
        assert "not found" in err.lower()

    def test_new_unsupported_format_exit_1(self, tmp_path, capsys):
        src = tmp_path / "book.rtf"
        src.write_text("dummy", encoding="utf-8")
        assert main(["new", str(src)]) == 1
        err = capsys.readouterr().err
        assert "Unsupported" in err or "unsupported" in err.lower()

    def test_new_unsupported_language_exit_1(self, tmp_path, capsys):
        src = tmp_path / "book.txt"
        src.write_text("Chapter 1\n\nText.\n", encoding="utf-8")
        assert main(["new", str(src), "--lang", "zz-not-a-lang"]) == 1
        err = capsys.readouterr().err
        assert "Unsupported language" in err or "language" in err.lower()


# ---------------------------------------------------------------------------
# cast
# ---------------------------------------------------------------------------

class TestCast:
    def test_cast_success(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["cast", "Alice", "af_bella", "-p", str(path)])
        assert code == 0
        assert "Cast Alice as af_bella" in capsys.readouterr().out
        loaded = AudiobookProject.load(path)
        voice, _ = loaded.casting.get_voice("Alice")
        assert voice == "af_bella"

    def test_cast_with_emotion_prints_emotion(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["cast", "Alice", "af_bella", "-e", "nervous", "-p", str(path)])
        assert code == 0
        assert "nervous" in capsys.readouterr().out

    def test_cast_missing_character_and_voice_exit_1(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        # No positionals -> helpful error, exit 1 (not argparse 2; nargs="?").
        code = main(["cast", "-p", str(path)])
        assert code == 1
        out = capsys.readouterr().out
        assert "requires a character and a voice" in out

    def test_cast_unknown_voice_is_non_fatal(self, tmp_path, capsys):
        # _warn_unknown_voice is deliberately non-fatal: a pluggable engine may
        # expose ids outside the built-in catalog, and with no voice backend
        # installed the check is skipped entirely. Either way the cast persists.
        path = _save_project(tmp_path)
        code = main(["cast", "Alice", "af_not_a_real_voice", "-p", str(path)])
        assert code == 0
        voice, _ = AudiobookProject.load(path).casting.get_voice("Alice")
        assert voice == "af_not_a_real_voice"

    def test_cast_force_skips_voice_check(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["cast", "Alice", "zz_custom", "--force", "-p", str(path)])
        assert code == 0
        assert "unknown voice" not in capsys.readouterr().err.lower()

    def test_cast_missing_project_exit_1(self, tmp_path, capsys):
        missing = tmp_path / "ghost.audiobooker"
        code = main(["cast", "Alice", "af_bella", "-p", str(missing)])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# compile
# ---------------------------------------------------------------------------

class TestCompile:
    def test_compile_success(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["compile", "-p", str(path)])
        assert code == 0
        assert "Compiled" in capsys.readouterr().out

    def test_compile_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["compile", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        for key in (
            "title", "chapters", "utterances", "speakers_resolved",
            "quality", "attribution_quality", "uncast_speakers",
            "dialogue_unattributed_rate",
        ):
            assert key in payload, key
        assert payload["title"] == "Setup Test Book"
        assert isinstance(payload["uncast_speakers"], list)

    def test_compile_dry_run_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["compile", "-p", str(path), "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert "speakers" in payload
        assert isinstance(payload["speakers"], list)

    def test_compile_dry_run_table(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["compile", "-p", str(path), "--dry-run"])
        assert code == 0
        assert "DRY RUN" in capsys.readouterr().out

    def test_compile_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["compile", "-p", str(tmp_path / "no.audiobooker")])
        assert code == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# info / load
# ---------------------------------------------------------------------------

class TestInfo:
    def test_info_prints_title_author(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["info", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Setup Test Book" in out
        assert "Test Author" in out

    def test_info_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["info", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        for key in ("title", "author", "chapters", "total_words", "compiled"):
            assert key in payload, key
        assert payload["title"] == "Setup Test Book"

    def test_info_verbose_shows_casting(self, tmp_path, capsys):
        path = _save_project(tmp_path, compile_it=True)
        assert main(["info", "-p", str(path), "-v"]) == 0
        out = capsys.readouterr().out
        assert "Casting" in out

    def test_info_missing_project_exit_1(self, tmp_path, capsys):
        assert main(["info", "-p", str(tmp_path / "x.audiobooker")]) == 1
        assert "Error" in capsys.readouterr().err

    def test_load_prints_loaded(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["load", str(path)]) == 0
        assert "Loaded project" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# voices
# ---------------------------------------------------------------------------

class TestVoices:
    def test_voices_lists_catalog(self, capsys):
        assert main(["voices"]) == 0
        assert "af_heart" in capsys.readouterr().out

    def test_voices_json_schema(self, capsys):
        assert main(["voices", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        for key in ("engine", "source", "backend", "voices"):
            assert key in payload, key
        assert isinstance(payload["voices"], list)
        assert payload["voices"], "catalog should never be empty"
        assert "voice_id" in payload["voices"][0]

    def test_voices_gender_filter(self, capsys):
        assert main(["voices", "-g", "female"]) == 0
        out = capsys.readouterr().out
        # af_/bf_ prefixes are female by the prefix convention.
        for line in out.splitlines():
            line = line.strip()
            if line.startswith(("af_", "am_", "bf_", "bm_")):
                assert line.startswith(("af_", "bf_")), line

    def test_voices_search_filter_json(self, capsys):
        assert main(["voices", "--search", "heart", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        for v in payload["voices"]:
            assert "heart" in v["voice_id"].lower()

    def test_voices_unknown_engine_refuses_exit_1(self, capsys):
        code = main(["voices", "--engine", "no-such-engine-xyz"])
        assert code == 1
        err = capsys.readouterr().err
        assert "engine" in err.lower()

    def test_voices_unknown_engine_json_refusal(self, capsys):
        code = main(["voices", "--engine", "no-such-engine-xyz", "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        # Structured error payload — stable four-key shape, nonzero exit.
        for key in ("code", "message", "hint", "retryable"):
            assert key in payload, key
        assert payload["code"]  # a nonempty machine-readable code


# ---------------------------------------------------------------------------
# chapters
# ---------------------------------------------------------------------------

class TestChapters:
    def test_chapters_lists(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["chapters", "-p", str(path)]) == 0
        assert "Chapters in" in capsys.readouterr().out

    def test_chapters_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["chapters", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert "title" in payload and "chapters" in payload
        assert isinstance(payload["chapters"], list)
        row = payload["chapters"][0]
        for key in ("index", "number", "title", "words", "excluded", "compiled"):
            assert key in row, key

    def test_chapters_rename(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["chapters", "rename", "0", "Prologue", "-p", str(path)])
        assert code == 0
        assert "Renamed chapter" in capsys.readouterr().out
        assert AudiobookProject.load(path).chapters[0].title == "Prologue"

    def test_chapters_reorder_bad_order_exit_1(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["chapters", "reorder", "a,b", "-p", str(path)])
        assert code == 1
        assert "comma-separated integers" in capsys.readouterr().out

    def test_chapters_exclude_out_of_range_exit_1(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        code = main(["chapters", "exclude", "999", "-p", str(path)])
        assert code == 1
        assert "Error" in capsys.readouterr().err

    def test_chapters_missing_project_exit_1(self, tmp_path, capsys):
        assert main(["chapters", "-p", str(tmp_path / "x.audiobooker")]) == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# speakers
# ---------------------------------------------------------------------------

class TestSpeakers:
    def test_speakers_auto_compiles_and_lists(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["speakers", "-p", str(path)]) == 0
        assert "Speakers in" in capsys.readouterr().out

    def test_speakers_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path, compile_it=True)
        assert main(["speakers", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert "title" in payload and "speakers" in payload
        assert isinstance(payload["speakers"], list)
        if payload["speakers"]:
            row = payload["speakers"][0]
            for key in ("speaker", "key", "voice", "lines"):
                assert key in row, key

    def test_speakers_missing_project_exit_1(self, tmp_path, capsys):
        assert main(["speakers", "-p", str(tmp_path / "x.audiobooker")]) == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# review-export
# ---------------------------------------------------------------------------

class TestReviewExport:
    def test_review_export_default_path(self, tmp_path, capsys):
        path = _save_project(tmp_path, compile_it=True)
        assert main(["review-export", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Review file created" in out
        assert (path.with_name(f"{path.stem}_review.txt")).exists()

    def test_review_export_explicit_output(self, tmp_path, capsys):
        path = _save_project(tmp_path, compile_it=True)
        dest = tmp_path / "script.txt"
        assert main(["review-export", "-p", str(path), "-o", str(dest)]) == 0
        assert dest.exists()

    def test_review_export_missing_project_exit_1(self, tmp_path, capsys):
        assert main(["review-export", "-p", str(tmp_path / "x.audiobooker")]) == 1
        assert "Error" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# from-stdin
# ---------------------------------------------------------------------------

class TestFromStdin:
    def test_from_stdin_creates_project(self, tmp_path, capsys, monkeypatch):
        import io

        monkeypatch.chdir(tmp_path)
        fake = io.StringIO("Chapter 1\n\nPiped text content here.\n")
        fake.isatty = lambda: False  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", fake)
        code = main(["from-stdin", "-t", "Piped Book"])
        assert code == 0
        assert "Project created" in capsys.readouterr().out
        assert (tmp_path / "Piped Book.audiobooker").exists()

    def test_from_stdin_empty_exit_1(self, tmp_path, capsys, monkeypatch):
        import io

        monkeypatch.chdir(tmp_path)
        fake = io.StringIO("   \n  \n")
        fake.isatty = lambda: False  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", fake)
        assert main(["from-stdin", "-t", "Empty"]) == 1
        assert "empty" in capsys.readouterr().err.lower()

    def test_from_stdin_tty_refuses_exit_1(self, tmp_path, capsys, monkeypatch):
        import io

        fake = io.StringIO("")
        fake.isatty = lambda: True  # type: ignore[assignment]
        monkeypatch.setattr("sys.stdin", fake)
        assert main(["from-stdin"]) == 1
        assert "No input on stdin" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------

class TestStatus:
    def test_status_no_cache(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["status", "-p", str(path)]) == 0
        out = capsys.readouterr().out
        assert "Project:" in out
        assert "not created yet" in out

    def test_status_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["status", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        for key in (
            "title", "author", "format", "chapters", "words",
            "cache_exists", "rendered_cached", "failed", "pending",
        ):
            assert key in payload, key
        assert payload["cache_exists"] is False

    def test_status_missing_project_json_error_on_stderr(self, tmp_path, capsys):
        # Error JSON goes to stderr; stdout stays clean for redirection.
        code = main(["status", "-p", str(tmp_path / "x.audiobooker"), "--json"])
        assert code == 1
        cap = capsys.readouterr()
        assert cap.out.strip() == ""
        payload = json.loads(cap.err)
        assert payload["code"] == "FILE_NOT_FOUND"
        for key in ("code", "message", "hint", "retryable"):
            assert key in payload, key


# ---------------------------------------------------------------------------
# diagnose
# ---------------------------------------------------------------------------

class TestDiagnose:
    def test_diagnose_returns_int_0_or_1(self, capsys):
        code = main(["diagnose"])
        assert code in (0, 1)
        out = capsys.readouterr().out
        assert "environment diagnostics" in out

    def test_diagnose_json_schema(self, capsys):
        code = main(["diagnose", "--json"])
        assert code in (0, 1)
        payload = json.loads(capsys.readouterr().out)
        for key in ("ok", "ready", "missing_required", "reachable_formats", "checks"):
            assert key in payload, key
        assert isinstance(payload["checks"], list)
        assert any(c["check"] == "python_version" for c in payload["checks"])
        # ebooklib is installed in this env -> present and ok.
        assert any(c["check"] == "dep.ebooklib" for c in payload["checks"])


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

class TestReport:
    def test_report_auto_compiles(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["report", "-p", str(path)]) == 0
        assert "Compile report" in capsys.readouterr().out

    def test_report_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path, compile_it=True)
        assert main(["report", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        for key in ("total_utterances", "total_dialogue", "attribution_quality"):
            assert key in payload, key


# ---------------------------------------------------------------------------
# cast-suggest
# ---------------------------------------------------------------------------

class TestCastSuggest:
    def test_cast_suggest_json_schema(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["cast-suggest", "-p", str(path), "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert "title" in payload and "suggestions" in payload
        assert isinstance(payload["suggestions"], list)
        if payload["suggestions"]:
            s = payload["suggestions"][0]
            assert "speaker" in s and "candidates" in s

    def test_cast_suggest_text(self, tmp_path, capsys):
        path = _save_project(tmp_path)
        assert main(["cast-suggest", "-p", str(path)]) == 0
        assert "Voice suggestions" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# find_project_file auto-detection via a real command
# ---------------------------------------------------------------------------

class TestAutoDetect:
    def test_info_autodetect_single_project(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _save_project(tmp_path, name="only.audiobooker")
        assert main(["info"]) == 0
        assert "Setup Test Book" in capsys.readouterr().out

    def test_info_multiple_projects_ambiguous_exit_1(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        _save_project(tmp_path, name="a.audiobooker")
        _save_project(tmp_path, name="b.audiobooker")
        assert main(["info"]) == 1
        assert "Error" in capsys.readouterr().err

    def test_info_no_project_exit_1(self, tmp_path, capsys, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert main(["info"]) == 1
        assert "Error" in capsys.readouterr().err
