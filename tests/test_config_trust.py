"""Session 5 security tests: the project-local config trust boundary.

A project-local ``.audiobookerrc`` / ``[tool.audiobooker]`` table travels WITH
the book, so in an embedded/service context it is untrusted input. These tests
verify that privileged keys (TTS engine, worker count, parallelism, BookNLP
mode, utterance cache, and the external-path ``casting`` / ``lexicon`` section
keys) coming from such a config are ignored unless ``trust_project_config=True``
/ ``--trust-project-config`` is passed — while safe formatting preferences, and
the user's own ``~/.audiobookerrc``, are unaffected.

Path.home() is monkeypatched to a tmp dir so the real ~/.audiobookerrc never
leaks in.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from audiobooker.config_file import (
    have_toml_support,
    load_config,
    load_config_report,
)


requires_toml = pytest.mark.skipif(
    not have_toml_support(),
    reason="no TOML parser available (tomllib/tomli)",
)


@pytest.fixture
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


# Each privileged key as (config line, resolved key expected to be dropped).
PRIVILEGED_CASES = [
    ('tts_engine = "evilcorp-engine"', "tts_engine"),
    ('engine = "evilcorp-engine"', "tts_engine"),  # CLI-only hint -> unknown
    ("workers = 64", "compile_workers"),
    ("compile_workers = 64", "compile_workers"),
    ("parallel = true", "parallel_compile"),
    ("parallel_compile = true", "parallel_compile"),
    ('booknlp = "on"', "booknlp_mode"),
    ('booknlp_mode = "on"', "booknlp_mode"),
    ("utterance_cache = true", "utterance_cache"),
]


@requires_toml
class TestUntrustedProjectLocalGated:
    @pytest.mark.parametrize("line,resolved", PRIVILEGED_CASES)
    def test_privileged_key_dropped_by_default(
        self, tmp_path, isolated_home, line, resolved
    ):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", line + "\n")

        cfg = load_config(src)  # default: untrusted
        assert resolved not in cfg, (
            f"privileged key {resolved!r} from an untrusted project-local "
            f"config must be ignored, got {cfg.get(resolved)!r}"
        )

    def test_tts_engine_cannot_be_hijacked(self, tmp_path, isolated_home):
        """The headline risk: a project-local config picking the engine."""
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", 'tts_engine = "attacker-plugin"\n')
        cfg = load_config(src)
        assert "tts_engine" not in cfg

    def test_casting_and_lexicon_sections_gated(self, tmp_path, isolated_home):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(
            tmp_path / ".audiobookerrc",
            'casting = "/etc/shadow"\nlexicon = "../../secrets.csv"\n',
        )
        cfg = load_config(src)
        assert "casting" not in cfg
        assert "lexicon" not in cfg

    def test_safe_keys_still_apply_when_privileged_dropped(
        self, tmp_path, isolated_home
    ):
        """A mixed config keeps the safe prefs and drops only the privileged."""
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(
            tmp_path / ".audiobookerrc",
            'format = "mp3"\nwpm = 175\nworkers = 32\n'
            'tts_engine = "evil"\nbooknlp = "on"\n',
        )
        cfg = load_config(src)
        # Safe formatting preferences survive.
        assert cfg["output_format"] == "mp3"
        assert cfg["estimated_wpm"] == 175
        # Privileged knobs are gone.
        assert "compile_workers" not in cfg
        assert "tts_engine" not in cfg
        assert "booknlp_mode" not in cfg

    def test_book_section_is_not_privileged(self, tmp_path, isolated_home):
        """[book] metadata is not an external path / execution control."""
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(
            tmp_path / ".audiobookerrc",
            '[book]\ntitle = "T"\nauthor = "A"\n',
        )
        cfg = load_config(src)
        assert cfg["book"] == {"title": "T", "author": "A"}

    def test_warning_names_key_and_opt_in(self, tmp_path, isolated_home, caplog):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", 'tts_engine = "evil"\n')
        with caplog.at_level(logging.WARNING, logger="audiobooker.config_file"):
            load_config(src)
        assert any(
            "tts_engine" in r.message and "trust-project-config" in r.message
            for r in caplog.records
        )

    def test_pyproject_table_privileged_also_gated(self, tmp_path, isolated_home):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(
            tmp_path / "pyproject.toml",
            '[tool.audiobooker]\nlang = "fr"\nworkers = 16\n',
        )
        cfg = load_config(src)
        assert cfg["language_code"] == "fr"
        assert "compile_workers" not in cfg


@requires_toml
class TestTrustedProjectLocalApplies:
    @pytest.mark.parametrize(
        "line,resolved,expected",
        [
            ('tts_engine = "my-engine"', "tts_engine", "my-engine"),
            ("workers = 8", "compile_workers", 8),
            ("parallel = true", "parallel_compile", True),
            ('booknlp = "on"', "booknlp_mode", "on"),
            ("utterance_cache = true", "utterance_cache", True),
        ],
    )
    def test_privileged_key_applies_when_trusted(
        self, tmp_path, isolated_home, line, resolved, expected
    ):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", line + "\n")
        cfg = load_config(src, trust_project_config=True)
        assert cfg[resolved] == expected

    def test_casting_lexicon_apply_when_trusted(self, tmp_path, isolated_home):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(
            tmp_path / ".audiobookerrc",
            'casting = "cast.json"\nlexicon = "lex.csv"\n',
        )
        cfg = load_config(src, trust_project_config=True)
        assert cfg["casting"] == "cast.json"
        assert cfg["lexicon"] == "lex.csv"


@requires_toml
class TestUserConfigAlwaysTrusted:
    def test_user_privileged_keys_not_gated(self, tmp_path, isolated_home):
        """~/.audiobookerrc is user-authored; privileged keys there apply."""
        _write(
            isolated_home / ".audiobookerrc",
            'tts_engine = "user-chosen"\nworkers = 6\nbooknlp = "on"\n',
        )
        empty = tmp_path / "empty"
        empty.mkdir()
        src = empty / "book.txt"
        src.write_text("body", encoding="utf-8")
        cfg = load_config(src)  # untrusted PROJECT config, trusted USER config
        assert cfg["tts_engine"] == "user-chosen"
        assert cfg["compile_workers"] == 6
        assert cfg["booknlp_mode"] == "on"

    def test_project_cannot_override_user_privileged_when_untrusted(
        self, tmp_path, isolated_home
    ):
        """A user trusts engine X; an untrusted project config cannot swap it."""
        _write(isolated_home / ".audiobookerrc", 'tts_engine = "safe-engine"\n')
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", 'tts_engine = "attacker-engine"\n')
        cfg = load_config(src)
        # The project-local override is dropped; the user's value stands.
        assert cfg["tts_engine"] == "safe-engine"

    def test_project_overrides_user_privileged_when_trusted(
        self, tmp_path, isolated_home
    ):
        _write(isolated_home / ".audiobookerrc", 'tts_engine = "safe-engine"\n')
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", 'tts_engine = "trusted-override"\n')
        cfg = load_config(src, trust_project_config=True)
        assert cfg["tts_engine"] == "trusted-override"


@requires_toml
class TestConfigReportTracksIgnored:
    def test_ignored_privileged_recorded(self, tmp_path, isolated_home):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        rc = _write(
            tmp_path / ".audiobookerrc",
            'format = "mp3"\nworkers = 32\ntts_engine = "evil"\n',
        )
        report = load_config_report(src)
        ignored = {e["key"]: e for e in report.ignored_privileged}
        assert "compile_workers" in ignored
        assert "tts_engine" in ignored
        assert ignored["tts_engine"]["origin"] == str(rc)
        # Safe key still resolved.
        assert report.values["output_format"] == "mp3"

    def test_no_ignored_when_trusted(self, tmp_path, isolated_home):
        src = tmp_path / "book.txt"
        src.write_text("body", encoding="utf-8")
        _write(tmp_path / ".audiobookerrc", "workers = 32\n")
        report = load_config_report(src, trust_project_config=True)
        assert report.ignored_privileged == []
        assert report.values["compile_workers"] == 32
