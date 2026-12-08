"""Atheris fuzz harness for TOML config resolution, model validation, format registry, and CLI parsing.

Run continuously on Linux with Atheris:
    python fuzz/fuzz_config_and_cli.py -max_total_time=60
"""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

try:
    import atheris
except ImportError:  # pragma: no cover - allows offline corpus tests without Atheris wheel
    atheris = None  # type: ignore[assignment]

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

if atheris is not None and hasattr(atheris, "instrument_imports"):
    with atheris.instrument_imports():
        from audiobooker import formats
        from audiobooker.cli import create_parser
        from audiobooker.config_file import (
            ConfigReport,
            _gate_project_privileged,
            _map_table,
            load_config_report,
        )
        from audiobooker.errors import ConfigValidationError
        from audiobooker.models import CastingTable, Character, ProjectConfig
else:
    from audiobooker import formats
    from audiobooker.cli import create_parser
    from audiobooker.config_file import (
        ConfigReport,
        _gate_project_privileged,
        _map_table,
        load_config_report,
    )
    from audiobooker.errors import ConfigValidationError
    from audiobooker.models import CastingTable, Character, ProjectConfig

_SUBCOMMANDS = [
    "new",
    "make",
    "compile",
    "render",
    "cast",
    "cast-fill",
    "cast-preset",
    "speakers",
    "emotions",
    "chapters",
    "pronunciation",
    "review-export",
    "review-import",
    "report",
    "podcast",
    "sample",
    "master-check",
    "export-chapters",
    "batch",
    "diagnose",
    "voices",
    "info",
    "status",
    "cache",
]

_PARSER = create_parser()


def TestOneInput(data: bytes) -> None:
    """Exercise TOML config loader, ProjectConfig/Character validation, and CLI argparse."""
    if atheris is None:
        raise RuntimeError("atheris (or an offline FuzzedDataProvider shim) is required")

    fdp = atheris.FuzzedDataProvider(data)
    mode = fdp.ConsumeIntInRange(0, 3)

    if mode == 0:
        # Project-local TOML config parsing + untrusted privilege gating
        toml_body = fdp.ConsumeUnicodeNoSurrogates(1024)
        trust = fdp.ConsumeBool()
        with tempfile.TemporaryDirectory() as tmp:
            rc_path = Path(tmp) / ".audiobookerrc"
            rc_path.write_text(toml_body, encoding="utf-8", errors="replace")
            book_path = Path(tmp) / "book.txt"
            book_path.write_text("hello", encoding="utf-8")
            try:
                report = load_config_report(book_path, trust_project_config=trust)
                assert isinstance(report, ConfigReport)
                assert isinstance(report.values, dict)
            except (ConfigValidationError, ValueError):
                pass
    elif mode == 1:
        # Direct _map_table + _gate_project_privileged on arbitrary key/value pairs
        raw: dict[str, object] = {}
        count = fdp.ConsumeIntInRange(0, 6)
        for _ in range(count):
            k = fdp.ConsumeUnicodeNoSurrogates(32)
            kind = fdp.ConsumeIntInRange(0, 3)
            if kind == 0:
                raw[k] = fdp.ConsumeUnicodeNoSurrogates(64)
            elif kind == 1:
                raw[k] = fdp.ConsumeIntInRange(-100, 1000)
            elif kind == 2:
                raw[k] = fdp.ConsumeBool()
            else:
                raw[k] = fdp.ConsumeFloatInRange(-10.0, 100.0)
        try:
            mapped = _map_table(raw, origin="fuzz")
            gated = _gate_project_privileged(mapped, origin="fuzz")
            assert "tts_engine" not in gated
            assert "compile_workers" not in gated
            assert "parallel_compile" not in gated
        except (ConfigValidationError, ValueError):
            pass
    elif mode == 2:
        # ProjectConfig / Character / CastingTable / AudioFormat validation
        fmt = fdp.ConsumeUnicodeNoSurrogates(24)
        formats.canonical(fmt)
        formats.needs_ffmpeg(fmt)
        try:
            ProjectConfig(
                output_format=fmt or "m4b",
                output_profile=fdp.ConsumeUnicodeNoSurrogates(24) or "podcast",
                global_speed=fdp.ConsumeFloatInRange(-5.0, 10.0),
                compile_workers=fdp.ConsumeIntInRange(-5, 64),
                emotion_confidence_threshold=fdp.ConsumeFloatInRange(-2.0, 2.0),
            )
        except (ConfigValidationError, ValueError):
            pass
        try:
            Character(
                name=fdp.ConsumeUnicodeNoSurrogates(32) or "Alice",
                voice=fdp.ConsumeUnicodeNoSurrogates(32) or "af_bella",
                speed=fdp.ConsumeFloatInRange(-5.0, 10.0),
                pitch_shift=fdp.ConsumeFloatInRange(-50.0, 50.0),
                emphasis=fdp.ConsumeFloatInRange(-5.0, 10.0),
            )
        except (ConfigValidationError, ValueError):
            pass
        try:
            CastingTable(unknown_character_behavior=fdp.ConsumeUnicodeNoSurrogates(16) or "narrator")
        except ValueError:
            pass
    else:
        # CLI argparse surface (must never raise unhandled exceptions beyond SystemExit)
        subcmd = fdp.PickValueInList(_SUBCOMMANDS)
        argc = fdp.ConsumeIntInRange(0, 6)
        argv = [subcmd] + [fdp.ConsumeUnicodeNoSurrogates(48) for _ in range(argc)]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                _PARSER.parse_args(argv)
            except SystemExit:
                pass


def main() -> None:
    if atheris is None:
        raise RuntimeError("atheris is required to run fuzz_config_and_cli.py")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
