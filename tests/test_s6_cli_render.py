"""Session 6: fast, in-memory unit tests for audiobooker/cli.py.

Focus (distinct from the setup agent's new/voices/cast/compile/config tests):

* the ``render`` command's dry-run plan, ``--json`` payloads, and the
  graceful "TTS backend unavailable" exit path (voice-soundboard is NOT
  installed in this environment, so a real render always refuses at the
  engine load with RENDER_BACKEND_UNAVAILABLE -> exit 1);
* selective-chapter render args, incompatible-flag rejection, bounds checks;
* the dialogue-attribution quality gate on render;
* ``resume``-shaped flags (``--no-resume``/``--from-chapter``);
* ``report``, ``status`` and ``diagnose`` commands;
* global CLI behaviour: ``--version``, argparse usage errors (exit 2),
  unknown subcommand, ``--silent``, and the top-level exit-code mapping.

No network, no ffmpeg, no real TTS. Builds projects with
``AudiobookProject.from_string`` and exercises the --dry-run plan plus the
graceful engine-unavailable branches — exactly the uncovered code.
"""

from __future__ import annotations

import json

import pytest

from audiobooker import AudiobookProject
from audiobooker.cli import main


# ---------------------------------------------------------------------------
# Fixtures / builders
# ---------------------------------------------------------------------------

# A pure-narration book: no uncast dialogue speakers and attribution_quality
# "ok", so it passes both pre-spend gates and proceeds to the real render,
# where the missing voice-soundboard backend is the only thing that stops it.
NARRATION = (
    "Chapter 1: The Quiet Town\n\n"
    "The sun rose over the hills quietly. The town was still asleep. "
    "Nothing moved for a long while.\n\n"
    "Chapter 2: The Morning After\n\n"
    "Later the bakers opened their shutters. Smoke drifted from the "
    "chimneys. The day had properly begun."
)

# Two speakers named once, then bare alternation: turn-tracking fills every
# gap, so nothing is `unknown` but attribution_quality is "failed". This is
# the exact shape the render quality gate exists to refuse. Mirrors the
# LEDGER fixture in test_render_gates_on_attribution_quality.py.
LEDGER = (
    "Chapter 1: The Scale\n\n"
    '"Two ounces light," said Halloran.\n\n'
    '"The scale is wrong," said Ines.\n\n'
    '"Then weigh it again."\n\n'
    '"I already did."\n\n'
    '"Do it once more."\n\n'
    '"It reads the same."\n\n'
    '"Then the scale is wrong."\n\n'
    '"That is what I said."\n'
)

# A book with a named dialogue speaker who is never cast -> the uncast
# dialogue-speaker gate should refuse without --force.
DIALOGUE = (
    "Chapter 1: Greetings\n\n"
    'The morning was bright. "Good morning," said Alice cheerfully. '
    '"Hello there," Bob replied with a smile.'
)


def _narration_project(tmp_path):
    p = AudiobookProject.from_string(NARRATION, title="Quiet", author="A")
    p.compile()
    p.config.validate_voices_on_render = False
    path = tmp_path / "quiet.audiobooker"
    p.save(path)
    return path


def _ledger_project(tmp_path):
    p = AudiobookProject.from_string(LEDGER, title="Ledger", author="A")
    p.compile()
    # Cast everyone so only the attribution-quality gate can refuse.
    for speaker in list(p.get_uncast_speakers()):
        p.cast(speaker, "af_bella")
    p.config.validate_voices_on_render = False
    path = tmp_path / "ledger.audiobooker"
    p.save(path)
    return path


def _dialogue_project(tmp_path):
    p = AudiobookProject.from_string(DIALOGUE, title="Greetings", author="A")
    p.compile()
    p.config.validate_voices_on_render = False
    path = tmp_path / "greet.audiobooker"
    p.save(path)
    return path


def _no_render(monkeypatch):
    """Make any accidental synthesis fail loudly instead of running."""
    calls: list = []

    def _boom(*a, **k):
        calls.append((a, k))
        raise AssertionError("no TTS/render must happen on this path")

    monkeypatch.setattr(AudiobookProject, "render", _boom)
    monkeypatch.setattr(AudiobookProject, "render_chapter", _boom)
    monkeypatch.setattr(
        "audiobooker.renderer.engine.render_project", _boom
    )
    return calls


# ---------------------------------------------------------------------------
# render --dry-run : full book
# ---------------------------------------------------------------------------


class TestRenderDryRunFullBook:
    def test_dry_run_json_payload_shape(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert payload["title"] == "Quiet"
        assert payload["would_refuse"] is False
        assert payload["attribution_quality"] == "ok"
        # Both numbering schemes present for every chapter.
        assert len(payload["chapters"]) == 2
        for i, ch in enumerate(payload["chapters"]):
            assert ch["index"] == i
            assert ch["number"] == i + 1
        assert payload["output"].endswith(".m4b")

    def test_dry_run_json_names_engine_and_resume(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(
            ["render", "-p", str(path), "--dry-run", "--json", "--no-resume"]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["resume"] is False
        assert payload["engine"]  # defaults to voice-soundboard

    def test_dry_run_human_output_lists_cast(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "Cast (" in out

    def test_dry_run_output_flag_is_honored(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        out_file = tmp_path / "custom.m4b"
        code = main(
            ["render", "-p", str(path), "--dry-run", "--json", "-o", str(out_file)]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["output"] == str(out_file)

    def test_dry_run_from_chapter_recorded(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(
            ["render", "-p", str(path), "--dry-run", "--json", "--from-chapter", "1"]
        )
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["from_chapter"] == 1


# ---------------------------------------------------------------------------
# render --dry-run : single chapter
# ---------------------------------------------------------------------------


class TestRenderDryRunSingleChapter:
    def test_single_chapter_dry_run_json(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "-c", "0", "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["dry_run"] is True
        assert len(payload["chapters"]) == 1
        assert payload["chapters"][0]["index"] == 0
        # Default single-chapter output name.
        assert payload["output"].endswith("chapter_000.wav")

    def test_single_chapter_dry_run_human(self, tmp_path, capsys, monkeypatch):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "-c", "1", "--dry-run"])
        assert code == 0
        out = capsys.readouterr().out
        assert "DRY RUN" in out
        assert "nothing was rendered" in out

    def test_single_chapter_out_of_range_refused(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "-c", "9", "--dry-run"])
        assert code == 1
        err = capsys.readouterr().err
        assert "out of range" in err

    def test_single_chapter_negative_index_refused(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "-c", "-1", "--dry-run"])
        assert code == 1
        assert "out of range" in capsys.readouterr().err

    def test_single_chapter_rejects_full_book_flags(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        # --acx is a full-book-only flag; combined with -c it must be rejected.
        code = main(["render", "-p", str(path), "-c", "0", "--acx", "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "SINGLE_CHAPTER_INCOMPATIBLE_FLAGS"


# ---------------------------------------------------------------------------
# render : attribution-quality quality gate
# ---------------------------------------------------------------------------


class TestRenderAttributionGate:
    def test_render_refuses_ledger_without_force(
        self, tmp_path, capsys, monkeypatch
    ):
        calls = _no_render(monkeypatch)
        path = _ledger_project(tmp_path)
        code = main(["render", "-p", str(path), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "ATTRIBUTION_QUALITY_FAILED"
        assert not calls

    def test_dry_run_flags_would_refuse_on_ledger(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _ledger_project(tmp_path)
        code = main(["render", "-p", str(path), "--dry-run", "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["attribution_quality"] == "failed"
        assert payload["would_refuse"] is True


# ---------------------------------------------------------------------------
# render : uncast dialogue-speaker gate
# ---------------------------------------------------------------------------


class TestRenderUncastGate:
    def test_render_refuses_uncast_dialogue_speaker(
        self, tmp_path, capsys, monkeypatch
    ):
        calls = _no_render(monkeypatch)
        path = _dialogue_project(tmp_path)
        code = main(["render", "-p", str(path), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        # Either gate may fire first; the uncast-speaker gate is the point.
        assert payload["code"] in (
            "UNCAST_DIALOGUE_SPEAKER",
            "ATTRIBUTION_QUALITY_FAILED",
        )
        assert not calls


# ---------------------------------------------------------------------------
# render : graceful engine/backend unavailable
# ---------------------------------------------------------------------------


class TestRenderBackendUnavailable:
    def test_full_render_refuses_without_backend(self, tmp_path, capsys):
        """voice-soundboard is not installed -> graceful exit 1, not a crash."""
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "RENDER_BACKEND_UNAVAILABLE"

    def test_single_chapter_render_refuses_without_backend(
        self, tmp_path, capsys
    ):
        path = _narration_project(tmp_path)
        code = main(["render", "-p", str(path), "-c", "0"])
        assert code == 1
        # Human path: RenderError prose on stderr mentioning the backend.
        err = capsys.readouterr().err
        assert "backend" in err.lower() or "voice-soundboard" in err.lower()

    def test_cover_not_found_is_refused_first(self, tmp_path, capsys):
        path = _narration_project(tmp_path)
        code = main(
            ["render", "-p", str(path), "--cover", str(tmp_path / "nope.jpg"),
             "--json"]
        )
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "COVER_NOT_FOUND"


# ---------------------------------------------------------------------------
# render : missing project / usage errors
# ---------------------------------------------------------------------------


class TestRenderProjectResolution:
    def test_missing_project_file_exit_code(self, tmp_path, capsys):
        # NOTE: render's try/except does not list FileNotFoundError among its
        # USER_ERROR_TYPES-style handlers (it catches RenderError/ImportError,
        # then a catch-all -> exit 2). So a missing project under `render`
        # maps to 2, while the structured payload still carries FILE_NOT_FOUND.
        missing = tmp_path / "ghost.audiobooker"
        code = main(["render", "-p", str(missing), "--json"])
        assert code == 2
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "FILE_NOT_FOUND"

    def test_bad_chapter_type_is_usage_error(self, tmp_path):
        path = _narration_project(tmp_path)
        with pytest.raises(SystemExit) as exc:
            main(["render", "-p", str(path), "-c", "notanumber"])
        assert exc.value.code == 2

    def test_bad_format_choice_is_usage_error(self, tmp_path):
        path = _narration_project(tmp_path)
        with pytest.raises(SystemExit) as exc:
            main(["render", "-p", str(path), "--format", "notaformat"])
        assert exc.value.code == 2


# ---------------------------------------------------------------------------
# report command
# ---------------------------------------------------------------------------


class TestReportCommand:
    def test_report_json(self, tmp_path, capsys):
        path = _narration_project(tmp_path)
        code = main(["report", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert "attribution_quality" in payload
        assert "total_utterances" in payload

    def test_report_human(self, tmp_path, capsys):
        path = _ledger_project(tmp_path)
        code = main(["report", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Compile report for" in out
        assert "Attribution:" in out

    def test_report_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["report", "-p", str(tmp_path / "ghost.audiobooker"), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "FILE_NOT_FOUND"


# ---------------------------------------------------------------------------
# status command
# ---------------------------------------------------------------------------


class TestStatusCommand:
    def test_status_json_no_cache(self, tmp_path, capsys):
        path = _narration_project(tmp_path)
        code = main(["status", "-p", str(path), "--json"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["title"] == "Quiet"
        assert payload["chapters"] == 2
        assert payload["cache_exists"] is False
        assert payload["pending"] == 2

    def test_status_human_no_cache(self, tmp_path, capsys):
        path = _narration_project(tmp_path)
        code = main(["status", "-p", str(path)])
        assert code == 0
        out = capsys.readouterr().out
        assert "Project: Quiet" in out
        assert "not created yet" in out

    def test_status_missing_project_exit_1(self, tmp_path, capsys):
        code = main(["status", "-p", str(tmp_path / "ghost.audiobooker"), "--json"])
        assert code == 1
        payload = json.loads(capsys.readouterr().err)
        assert payload["code"] == "FILE_NOT_FOUND"


# ---------------------------------------------------------------------------
# diagnose command
# ---------------------------------------------------------------------------


class TestDiagnoseCommand:
    def test_diagnose_json_has_voice_and_ffmpeg_checks(self, capsys):
        code = main(["diagnose", "--json"])
        payload = json.loads(capsys.readouterr().out)
        names = [c["check"] for c in payload["checks"]]
        assert "voice_engine" in names
        assert "ffmpeg" in names
        # Exit code tracks readiness.
        assert (code == 0) is bool(payload["ready"])

    def test_diagnose_reports_missing_backend_as_not_ready(self, monkeypatch, capsys):
        """When voice-soundboard is absent, the box is NOT ready."""
        import sys

        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        code = main(["diagnose", "--json"])
        payload = json.loads(capsys.readouterr().out)
        assert payload["ready"] is False
        assert "voice engine (voice-soundboard)" in payload["missing_required"]
        assert code == 1


# ---------------------------------------------------------------------------
# Global CLI behaviour
# ---------------------------------------------------------------------------


class TestGlobalCLI:
    def test_version_exits_0(self, capsys):
        with pytest.raises(SystemExit) as exc:
            main(["--version"])
        assert exc.value.code == 0
        out = capsys.readouterr().out
        assert "audiobooker" in out

    def test_no_command_prints_help_exit_0(self, capsys):
        code = main([])
        assert code == 0
        assert "usage" in capsys.readouterr().out.lower()

    def test_unknown_subcommand_is_usage_error(self):
        with pytest.raises(SystemExit) as exc:
            main(["frobnicate"])
        assert exc.value.code == 2

    def test_unknown_flag_is_usage_error(self, tmp_path):
        path = _narration_project(tmp_path)
        with pytest.raises(SystemExit) as exc:
            main(["render", "-p", str(path), "--nonexistent-flag"])
        assert exc.value.code == 2

    def test_silent_suppresses_dry_run_chatter(
        self, tmp_path, capsys, monkeypatch
    ):
        _no_render(monkeypatch)
        path = _narration_project(tmp_path)
        # The single-chapter dry-run plan is printed entirely through cli's
        # _out() (the full-book plan borrows the engine's dry_run_render, which
        # prints directly), so --silent here cleanly empties stdout.
        code = main(["render", "-p", str(path), "-c", "0", "--dry-run", "--silent"])
        assert code == 0
        out = capsys.readouterr().out
        assert out.strip() == ""

    def test_silent_and_debug_are_mutually_exclusive(self):
        with pytest.raises(SystemExit) as exc:
            main(["--silent", "--debug", "diagnose"])
        assert exc.value.code == 2
