"""Comprehensive unit, stdio subprocess, and real-boundary Tool Compass E2E tests
for `audiobooker.mcp_server` (`audiobooker mcp`) and `audiobooker.compass`
(`audiobooker compass`).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from audiobooker import (
    __version__,
    build_compass_client_config,
    build_compass_config,
    write_compass_config_file,
)
from audiobooker.cli import main as cli_main
from audiobooker.compass import (
    COMPASS_CLIENTS,
    COMPASS_EMBEDDERS,
    COMPASS_MODES,
    COMPASS_PRESET_SERVERS,
    COMPASS_RUNNERS,
    STUDIO_SERVER_IDS,
    CompassOptionError,
)
from audiobooker.mcp_server import (
    TOOLS,
    handle_jsonrpc_message,
    run_stdio_server,
)


# ---------------------------------------------------------------------------
# 1. MCP Tool Catalog & Annotations Contract
# ---------------------------------------------------------------------------


class TestMcpCatalogAndProtocol:
    EXPECTED_TOOLS: dict[str, dict[str, bool]] = {
        "audiobooker_diagnose": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_voices": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_inspect_book": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_suggest_casting": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_compile_project": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_project_status": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        "audiobooker_render": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    }

    def test_all_seven_tools_declare_four_hint_annotations_and_schemas(self):
        assert len(TOOLS) == 7
        by_name = {t["name"]: t for t in TOOLS}
        assert set(by_name.keys()) == set(self.EXPECTED_TOOLS.keys())

        for name, expected_ann in self.EXPECTED_TOOLS.items():
            tool = by_name[name]
            assert isinstance(tool.get("description"), str) and len(tool["description"]) > 20
            assert tool["annotations"] == expected_ann
            schema = tool["inputSchema"]
            assert schema["type"] == "object"
            assert "properties" in schema
            assert schema["additionalProperties"] is False

    def test_jsonrpc_handshake_ping_lists_and_errors(self):
        init = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            }
        )
        assert init is not None
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert init["result"]["serverInfo"] == {
            "name": "audiobooker",
            "version": __version__,
        }

        # Unknown protocol version negotiates down cleanly to default
        init_future = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "2099-01-01"},
            }
        )
        assert init_future is not None
        assert init_future["result"]["protocolVersion"] == "2024-11-05"

        # Notifications return None (no response emitted)
        assert (
            handle_jsonrpc_message(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
            is None
        )

        # ping / tools/list / resources/list / prompts/list
        assert handle_jsonrpc_message({"jsonrpc": "2.0", "id": 3, "method": "ping"}) == {
            "jsonrpc": "2.0",
            "id": 3,
            "result": {},
        }
        tl = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        assert tl is not None and len(tl["result"]["tools"]) == 7

        rl = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 5, "method": "resources/list"})
        assert rl is not None and rl["result"] == {"resources": []}
        pl = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 6, "method": "prompts/list"})
        assert pl is not None and pl["result"] == {"prompts": []}

        # Protocol errors: -32600, -32601, -32602
        bad_req = handle_jsonrpc_message({"id": 7, "method": "ping"})
        assert bad_req is not None and bad_req["error"]["code"] == -32600

        no_method = handle_jsonrpc_message({"jsonrpc": "2.0", "id": 8})
        assert no_method is not None and no_method["error"]["code"] == -32600

        bad_params = handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 9, "method": "ping", "params": ["not-object"]}
        )
        assert bad_params is not None and bad_params["error"]["code"] == -32602

        unknown_method = handle_jsonrpc_message(
            {"jsonrpc": "2.0", "id": 10, "method": "unknown/method"}
        )
        assert unknown_method is not None and unknown_method["error"]["code"] == -32601

        unknown_tool = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        assert unknown_tool is not None and unknown_tool["error"]["code"] == -32602

        bad_tool_args = handle_jsonrpc_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "audiobooker_diagnose", "arguments": "not-dict"},
            }
        )
        assert bad_tool_args is not None and bad_tool_args["error"]["code"] == -32602

    def test_stdio_framing_line_header_batch_and_parse_errors(self):
        # Mix newline-delimited, Content-Length framed, batch, and invalid JSON
        ping_body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8")
        batch_body = json.dumps(
            [
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            ]
        ).encode("utf-8")
        empty_batch = b"[]\n"
        bad_json = b"{not valid json}\n"
        header_msg = f"Content-Length: {len(ping_body)}\r\nContent-Type: application/json\r\n\r\n".encode(
            "ascii"
        ) + ping_body

        in_buf = io.BytesIO(
            b"\n"
            + ping_body
            + b"\n"
            + header_msg
            + b"\n"
            + batch_body
            + b"\n"
            + empty_batch
            + bad_json
        )
        out_buf = io.BytesIO()

        rc = run_stdio_server(stdin=in_buf, stdout=out_buf)
        assert rc == 0
        raw_out = out_buf.getvalue().decode("utf-8")
        assert "Content-Length:" in raw_out
        assert '"id": 1' in raw_out
        assert '"id": 2' in raw_out
        assert "-32600" in raw_out
        assert "-32700" in raw_out


# ---------------------------------------------------------------------------
# 2. All 7 MCP Tools Functional Coverage + Real Subprocess Stdio
# ---------------------------------------------------------------------------


def _call_tool(name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, dict[str, Any]]:
    resp = handle_jsonrpc_message(
        {
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
    )
    assert resp is not None and "result" in resp
    res = resp["result"]
    is_err = bool(res.get("isError"))
    parsed = json.loads(res["content"][0]["text"])
    assert res["structuredContent"] == parsed
    return is_err, parsed


class TestMcpSevenToolsExecution:
    def _write_sample_book(self, tmp_path: Path) -> Path:
        book = tmp_path / "voyage.txt"
        book.write_text(
            "Chapter 1: Departure\n\n"
            "The morning tide carried the ship past the lighthouse.\n\n"
            '"Check the compass," said Alice.\n\n'
            '"Heading due north," George replied calmly.\n\n'
            "Chapter 2: Open Sea\n\n"
            "Stars filled the clear night sky above the deck.\n\n"
            '"All is quiet tonight," said Alice.\n',
            encoding="utf-8",
        )
        return book

    def test_diagnose_and_voices_tools(self):
        is_err, diag = _call_tool("audiobooker_diagnose")
        assert not is_err
        assert diag["version"] == __version__
        check_names = {c["check"] for c in diag["checks"]}
        assert {"python_version", "dep.ebooklib", "voice_engine", "ffmpeg"}.issubset(
            check_names
        )

        is_err, voices = _call_tool(
            "audiobooker_voices", {"gender": "female", "language": "en", "query": "heart"}
        )
        assert not is_err
        assert voices["count"] >= 1
        assert any(v["voice_id"] == "af_heart" for v in voices["voices"])

    def test_inspect_suggest_compile_status_and_render_workflow(
        self, tmp_path, monkeypatch
    ):
        book_path = self._write_sample_book(tmp_path)

        # 1. inspect_book (read-only: does not create .audiobooker file)
        is_err, inspected = _call_tool(
            "audiobooker_inspect_book", {"source_path": str(book_path)}
        )
        assert not is_err
        assert inspected["chapter_count"] == 2
        assert inspected["total_words"] > 20
        assert not book_path.with_suffix(".audiobooker").exists()

        # 2. suggest_casting on raw source book (still read-only)
        is_err, suggested = _call_tool(
            "audiobooker_suggest_casting", {"path": str(book_path), "top_n": 2}
        )
        assert not is_err
        assert suggested["total_speakers"] >= 2
        speaker_names = {s["speaker"] for s in suggested["speakers"]}
        assert "narrator" in speaker_names
        assert not book_path.with_suffix(".audiobooker").exists()

        # 3. compile_project creates & saves .audiobooker project
        proj_path = tmp_path / "voyage.audiobooker"
        is_err, compiled = _call_tool(
            "audiobooker_compile_project",
            {
                "source_path": str(book_path),
                "project_path": str(proj_path),
                "emotion_preset": "dramatic",
                "auto_cast": True,
                "cast": {"narrator": "bm_george"},
            },
        )
        assert not is_err
        assert proj_path.exists()
        assert compiled["chapter_count"] == 2
        assert compiled["total_utterances"] >= 4
        assert compiled["casting"]["narrator"] == "bm_george"
        assert compiled["uncast_speakers"] == []

        # Refuses overwriting existing project when overwrite=False
        is_err, err_overwrite = _call_tool(
            "audiobooker_compile_project",
            {"source_path": str(book_path), "project_path": str(proj_path)},
        )
        assert is_err
        assert err_overwrite["code"] == "INVALID_VALUE"

        # Recompiling existing project_path (without source_path) is idempotent
        is_err, recompiled = _call_tool(
            "audiobooker_compile_project", {"project_path": str(proj_path)}
        )
        assert not is_err
        assert recompiled["chapter_count"] == 2

        # 4. project_status
        is_err, status = _call_tool(
            "audiobooker_project_status", {"project_path": str(proj_path)}
        )
        assert not is_err
        assert status["compiled"] is True
        assert status["chapter_count"] == 2
        assert status["review"] is not None
        assert status["cache"]["exists"] is False

        # 5. render (dry_run=True: zero spend)
        is_err, dry = _call_tool(
            "audiobooker_render",
            {
                "project_path": str(proj_path),
                "chapters": "1",
                "dry_run": True,
                "format": "wav",
            },
        )
        assert not is_err
        assert dry["dry_run"] is True
        assert dry["selected_chapter_count"] == 1
        assert dry["would_refuse"] is False

        # 6. Live render with mock backend + fake assembler when ffmpeg or real audio tested
        from audiobooker.renderer.output import AssemblyResult

        def _fake_wav_assembler(chapter_files, output_path, **_kwargs):
            shutil.copy(str(chapter_files[0][0]), str(output_path))
            return AssemblyResult(
                output_path=Path(output_path),
                chapters_embedded=True,
                mastering_applied=True,
            )

        monkeypatch.setenv("AUDIOBOOKER_SOUNDBOARD_BACKEND", "mock")
        monkeypatch.setattr(
            "audiobooker.renderer.output.assemble_wav",
            _fake_wav_assembler,
        )
        monkeypatch.setattr(
            "audiobooker.renderer.output.check_ffmpeg",
            lambda: True,
        )
        # Stub voice engine when voice_soundboard is absent on 3.10/3.11 legs
        render_args: dict[str, Any] = {
            "project_path": str(proj_path),
            "output_path": str(tmp_path / "voyage_ch1.wav"),
            "chapters": "1",
            "format": "wav",
            "force": True,
        }
        try:
            if sys.modules.get("voice_soundboard", "UNSET") is None:
                raise ImportError("voice_soundboard explicitly blocked")
            import voice_soundboard  # noqa: F401
        except ImportError:
            import wave as _wave

            from audiobooker.renderer.protocols import SynthesisResult

            class _StubTTSEngine:
                name = "stub"
                available_voices = set(compiled["casting"].values()) | {
                    "af_bella",
                    "bm_george",
                    "am_michael",
                }

                def synthesize(
                    self,
                    script: str,
                    voices: dict[str, str],
                    output_path: Path,
                    progress_callback: Any = None,
                ) -> SynthesisResult:
                    out_p = Path(output_path)
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    with _wave.open(str(out_p), "wb") as wf:
                        wf.setnchannels(1)
                        wf.setsampwidth(2)
                        wf.setframerate(24000)
                        wf.writeframes(b"\x10\x00" * 2400)
                    if progress_callback:
                        progress_callback(1, 1)
                    return SynthesisResult(audio_path=out_p, duration_seconds=0.1)

            monkeypatch.setattr(
                "audiobooker.renderer.engine.get_default_engine",
                lambda *_a, **_kw: _StubTTSEngine(),
            )
            render_args["engine"] = "stub"

        out_wav = tmp_path / "voyage_ch1.wav"
        is_err, rendered = _call_tool(
            "audiobooker_render",
            render_args,
        )
        assert not is_err, f"Unexpected render error: {rendered}"
        assert rendered["dry_run"] is False
        assert rendered["rendered"] == 1
        assert rendered["is_complete"] is True
        assert out_wav.exists()

        # 7. project_status now sees the populated render cache manifest!
        is_err, status_after = _call_tool(
            "audiobooker_project_status", {"project_path": str(proj_path)}
        )
        assert not is_err
        assert status_after["cache"]["exists"] is True
        assert status_after["cache"]["rendered_cached"] >= 1
        assert status_after["cache"]["cache_bytes"] > 0

        # 8. suggest_casting on an already-compiled .audiobooker project
        is_err, suggested_proj = _call_tool(
            "audiobooker_suggest_casting", {"path": str(proj_path), "top_n": 3}
        )
        assert not is_err
        assert suggested_proj["total_speakers"] >= 2

    def test_workflow_without_voice_soundboard_installed(self, tmp_path, monkeypatch):
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        self.test_inspect_suggest_compile_status_and_render_workflow(tmp_path, monkeypatch)

    def test_mcp_additional_branches_and_refusals(self, tmp_path, monkeypatch):
        # Folder source inspection + chapter_delimiter + default project_path derivation
        chap_dir = tmp_path / "book_folder"
        chap_dir.mkdir()
        (chap_dir / "01_one.txt").write_text("Chapter 1\n\nHello world.", encoding="utf-8")
        is_err, folder_info = _call_tool(
            "audiobooker_inspect_book", {"source_path": str(chap_dir)}
        )
        assert not is_err
        assert folder_info["chapter_count"] == 1

        delim_txt = tmp_path / "scenes.txt"
        delim_txt.write_text("Scene 1\n\nOpening.\n\nScene 2\n\nClosing.", encoding="utf-8")
        is_err, delim_info = _call_tool(
            "audiobooker_inspect_book",
            {"source_path": str(delim_txt), "chapter_delimiter": r"^Scene \d+"},
        )
        assert not is_err and delim_info["chapter_count"] == 2

        # compile_project without explicit project_path derives beside source_path
        is_err, derived_comp = _call_tool(
            "audiobooker_compile_project", {"source_path": str(delim_txt)}
        )
        assert not is_err
        assert delim_txt.with_suffix(".audiobooker").exists()

        # dry_run render on an uncompiled project exercises in-memory scratch compile
        uncomp_proj_path = tmp_path / "uncomp.audiobooker"
        from audiobooker import AudiobookProject

        uncomp_proj = AudiobookProject.from_string("Chapter 1\n\nA quiet morning.", title="Uncomp")
        uncomp_proj.save(uncomp_proj_path)
        is_err, dry_uncomp = _call_tool(
            "audiobooker_render",
            {"project_path": str(uncomp_proj_path), "dry_run": True},
        )
        assert not is_err and dry_uncomp["dry_run"] is True
        assert not AudiobookProject.load(uncomp_proj_path).chapters[0].is_compiled

        # Unsupported extension
        bad_ext = tmp_path / "weird.xyz"
        bad_ext.write_text("hi", encoding="utf-8")
        is_err, bad_ext_err = _call_tool(
            "audiobooker_inspect_book", {"source_path": str(bad_ext)}
        )
        assert is_err and bad_ext_err["code"] == "INVALID_VALUE"

        # Empty required strings & out-of-range parameters
        is_err, e1 = _call_tool("audiobooker_inspect_book", {"source_path": ""})
        assert is_err and e1["code"] == "INVALID_VALUE"

        is_err, e2 = _call_tool("audiobooker_suggest_casting", {"path": ""})
        assert is_err and e2["code"] == "INVALID_VALUE"

        is_err, e3 = _call_tool(
            "audiobooker_suggest_casting", {"path": str(chap_dir), "top_n": 99}
        )
        assert is_err and e3["code"] == "INVALID_VALUE"

        is_err, e4 = _call_tool("audiobooker_compile_project", {})
        assert is_err and e4["code"] == "INVALID_VALUE"

        is_err, e5 = _call_tool(
            "audiobooker_compile_project",
            {"source_path": str(chap_dir), "cast": "not-a-dict"},  # type: ignore[dict-item]
        )
        assert is_err and e5["code"] == "INVALID_VALUE"

        is_err, e6 = _call_tool(
            "audiobooker_compile_project",
            {"source_path": str(chap_dir), "emotion_preset": "invalid_preset"},
        )
        assert is_err and e6["code"] == "INVALID_VALUE"

        # Compile project WITH uncast speaker (auto_cast=False) and test render refusal
        book = self._write_sample_book(tmp_path)
        uncast_proj = tmp_path / "uncast.audiobooker"
        is_err, comp = _call_tool(
            "audiobooker_compile_project",
            {
                "source_path": str(book),
                "project_path": str(uncast_proj),
                "auto_cast": False,
            },
        )
        assert not is_err
        assert len(comp["uncast_speakers"]) >= 1

        # Render refuses uncast dialogue speaker without force=True
        is_err, render_refused = _call_tool(
            "audiobooker_render",
            {"project_path": str(uncast_proj), "format": "wav"},
        )
        assert is_err and "uncast dialogue speakers" in render_refused["message"]

        # Invalid render format & jobs
        is_err, bad_fmt = _call_tool(
            "audiobooker_render",
            {"project_path": str(uncast_proj), "format": "ogg"},
        )
        assert is_err and bad_fmt["code"] == "INVALID_VALUE"

        is_err, bad_jobs = _call_tool(
            "audiobooker_render",
            {"project_path": str(uncast_proj), "jobs": 0},
        )
        assert is_err and bad_jobs["code"] == "INVALID_VALUE"

        # Diagnose & voices fallback when voice_soundboard is absent + VOICE_SOUNDBOARD_TTS_URL set
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        monkeypatch.setenv("VOICE_SOUNDBOARD_TTS_URL", "http://127.0.0.1:8880/tts")
        is_err, diag_http = _call_tool("audiobooker_diagnose")
        assert not is_err
        ve_check = next(c for c in diag_http["checks"] if c["check"] == "voice_engine")
        assert ve_check["status"] == "ok"
        assert "remote HTTP TTS" in ve_check["value"]

        is_err, offline_voices = _call_tool(
            "audiobooker_voices", {"accent": "british"}
        )
        assert not is_err
        assert offline_voices["source"] == "builtin-catalog"
        assert all("british" in v["accent"] for v in offline_voices["voices"])

        # Diagnose when voice_soundboard is absent and NO VOICE_SOUNDBOARD_TTS_URL is set
        monkeypatch.delenv("VOICE_SOUNDBOARD_TTS_URL", raising=False)
        is_err, diag_missing = _call_tool("audiobooker_diagnose")
        assert not is_err
        ve_missing = next(c for c in diag_missing["checks"] if c["check"] == "voice_engine")
        assert ve_missing["status"] == "info"

        # Diagnose when voice_soundboard raises VoiceBackendIncompatibleError
        from audiobooker.casting.voice_registry import VoiceBackendIncompatibleError

        monkeypatch.setattr(
            "audiobooker.mcp_server.get_available_voices",
            lambda *_a, **_kw: (_ for _ in ()).throw(
                VoiceBackendIncompatibleError(module="voice_soundboard.compiler.voices")
            ),
        )
        is_err, diag_incompat = _call_tool("audiobooker_diagnose")
        assert not is_err
        assert diag_incompat["ok"] is False

        # Structured AudiobookerError formatting + missing render args
        is_err, missing_proj = _call_tool("audiobooker_render", {"project_path": ""})
        assert is_err and missing_proj["code"] == "INVALID_VALUE"

        is_err, unknown_eng = _call_tool(
            "audiobooker_voices", {"engine": "nonexistent_engine_xyz"}
        )
        assert is_err and unknown_eng["code"] == "INPUT_UNKNOWN_ENGINE"

        # Negative Content-Length framing error & header-framed batch
        hdr_batch = json.dumps([{"jsonrpc": "2.0", "id": 77, "method": "ping"}]).encode("utf-8")
        stream_in = io.BytesIO(
            b"Content-Length: -5\r\n\r\n"
            + f"Content-Length: {len(hdr_batch)}\r\n\r\n".encode("ascii")
            + hdr_batch
        )
        stream_out = io.BytesIO()
        assert run_stdio_server(stdin=stream_in, stdout=stream_out) == 0
        out_str = stream_out.getvalue().decode("utf-8")
        assert "-32700" in out_str and '"id": 77' in out_str

    def test_mcp_tool_error_shapes_on_missing_files(self, tmp_path):
        is_err, err = _call_tool(
            "audiobooker_inspect_book",
            {"source_path": str(tmp_path / "missing.epub")},
        )
        assert is_err
        assert err["code"] == "FILE_NOT_FOUND"

        is_err, err2 = _call_tool(
            "audiobooker_project_status",
            {"project_path": str(tmp_path / "missing.audiobooker")},
        )
        assert is_err
        assert err2["code"] == "FILE_NOT_FOUND"

    def test_real_cli_mcp_subprocess_over_stdio(self):
        proc = subprocess.Popen(
            [sys.executable, "-m", "audiobooker.cli", "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdin is not None and proc.stdout is not None
        try:
            requests = [
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "subprocess-test", "version": "1.0"},
                    },
                },
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "audiobooker_voices", "arguments": {"gender": "male"}},
                },
            ]
            payload = "\n".join(json.dumps(r) for r in requests) + "\n"
            out_bytes, err_bytes = proc.communicate(
                input=payload.encode("utf-8"), timeout=20
            )
            assert proc.returncode == 0, err_bytes.decode("utf-8", errors="replace")
            lines = [
                json.loads(line)
                for line in out_bytes.decode("utf-8").splitlines()
                if line.strip()
            ]
            assert len(lines) == 3
            assert lines[0]["id"] == 1
            assert lines[0]["result"]["serverInfo"]["name"] == "audiobooker"
            assert lines[1]["id"] == 2
            assert len(lines[1]["result"]["tools"]) == 7
            assert lines[2]["id"] == 3
            assert lines[2]["result"]["isError"] is False
        finally:
            if proc.poll() is None:
                proc.kill()


# ---------------------------------------------------------------------------
# 3. Tool Compass v2.6.1 Builders & CLI Subcommand
# ---------------------------------------------------------------------------


class TestCompassBuildersAndCli:
    @pytest.mark.parametrize("mode", COMPASS_MODES)
    def test_all_preset_modes(self, mode):
        cfg = build_compass_config(mode=mode)
        assert tuple(cfg["backends"].keys()) == COMPASS_PRESET_SERVERS[mode]
        assert cfg["default_top_k"] == 6
        assert cfg["min_confidence"] == 0.25
        assert cfg["hybrid_search"] is True
        assert cfg["progressive_disclosure"] is True
        assert cfg["compass_inline_schemas_top_n"] == 2
        assert cfg["auto_sync"] is True

    @pytest.mark.parametrize("embedder", COMPASS_EMBEDDERS)
    def test_all_embedder_profiles(self, embedder):
        cfg = build_compass_config(mode="solo", embedder=embedder)
        if embedder == "ollama":
            assert cfg["embedding_provider"] == "ollama"
            assert cfg["ollama_url"] == "http://localhost:11434"
            assert cfg["embedding_model"] == "nomic-embed-text"
        elif embedder == "npu":
            assert cfg["embedding_provider"] == "ollama"
            assert cfg["ollama_url"] == "http://127.0.0.1:11491"
            assert cfg["embedding_model"] == "bge-base-en-v1.5"
            assert cfg["embedding_query_prefix"] == ""
            assert cfg["embedding_document_prefix"] == ""
        elif embedder == "openai-compatible":
            assert cfg["embedding_provider"] == "openai-compatible"
            assert cfg["embedding_base_url"] == "http://127.0.0.1:1234"
            assert cfg["embedding_model"] == "text-embedding-3-small"
        else:
            assert cfg["embedding_provider"] == "hash"

    def test_verified_studio_launcher_commands(self):
        cfg = build_compass_config(
            mode="full-studio",
            local=False,
            tts_url="http://127.0.0.1:8880/v1/audio/speech",
            soundboard_backend="kokoro",
        )
        b = cfg["backends"]
        assert set(b.keys()) == set(STUDIO_SERVER_IDS)
        assert b["audiobooker"]["command"] == "uvx"
        assert b["audiobooker"]["args"] == ["--from", "audiobooker-ai", "audiobooker", "mcp"]
        assert (
            b["audiobooker"]["env"]["VOICE_SOUNDBOARD_TTS_URL"]
            == "http://127.0.0.1:8880/v1/audio/speech"
        )
        assert b["audiobooker"]["env"]["AUDIOBOOKER_SOUNDBOARD_BACKEND"] == "kokoro"
        assert b["voice"]["args"] == ["-y", "@mcptoolshop/voice-soundboard-mcp"]
        assert b["jam"]["args"] == [
            "-y",
            "-p",
            "@mcptoolshop/ai-jam-sessions",
            "ai-jam-sessions-mcp",
        ]
        assert b["humor"]["args"] == ["-y", "@mcptoolshop/sensor-humor"]
        assert b["storyboard"]["args"] == ["-y", "@storyboard-os/mcp"]
        assert b["world"]["args"] == ["-y", "@world-forge/mcp"]
        assert b["intern"]["args"] == ["-y", "ollama-intern-mcp"]
        assert b["knowledge"]["args"] == [
            "-y",
            "-p",
            "@mcptoolshop/repo-knowledge",
            "rk",
            "mcp",
        ]
        assert b["polyglot"]["args"] == ["-y", "@mcptoolshop/polyglot-mcp"]

        local_cfg = build_compass_config(
            mode="solo",
            servers=["audiobooker", "audiobooker", "voice"],
            local=True,
        )
        assert list(local_cfg["backends"].keys()) == ["audiobooker", "voice"]
        assert local_cfg["backends"]["audiobooker"]["command"] == sys.executable
        assert local_cfg["backends"]["audiobooker"]["args"] == [
            "-m",
            "audiobooker.cli",
            "mcp",
        ]

    @pytest.mark.parametrize("client", COMPASS_CLIENTS)
    @pytest.mark.parametrize("runner", COMPASS_RUNNERS)
    def test_client_x_runner_matrix(self, client, runner):
        snippet = build_compass_client_config(
            client=client,
            runner=runner,
            config_path="/etc/compass_config.json",
            server_name="studio-compass",
        )
        if client == "vscode":
            entry = snippet["mcp"]["servers"]["studio-compass"]
        else:
            entry = snippet["mcpServers"]["studio-compass"]

        if runner == "npx":
            assert entry["command"] == "npx"
            assert entry["args"] == ["-y", "@mcptoolshop/tool-compass", "serve"]
        elif runner == "uvx":
            assert entry["command"] == "uvx"
            assert entry["args"] == ["tool-compass", "serve"]
        elif runner == "python":
            assert entry["command"] == "tool-compass"
        else:
            assert entry["command"] == "docker"
            assert "ghcr.io/mcp-tool-shop-org/tool-compass:gateway" in entry["args"]

    def test_write_compass_config_file_is_bom_free_utf8_and_cli_works(
        self, tmp_path, capsys
    ):
        cfg = build_compass_config(mode="creative-worlds", embedder="npu")
        target = tmp_path / "nested" / "compass_config.json"
        written = write_compass_config_file(target, cfg)
        assert Path(written) == target.resolve()
        raw_bytes = target.read_bytes()
        assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "Config must be BOM-free UTF-8"
        assert json.loads(raw_bytes.decode("utf-8")) == cfg

        # CLI: write config file
        cli_out = tmp_path / "cli_compass.json"
        assert (
            cli_main(
                [
                    "compass",
                    "--mode",
                    "solo",
                    "--local",
                    "--embedder",
                    "hash",
                    "--out",
                    str(cli_out),
                ]
            )
            == 0
        )
        human = capsys.readouterr().out
        assert "Wrote Tool Compass config (audiobooker)" in human
        assert json.loads(cli_out.read_text(encoding="utf-8"))["embedding_provider"] == "hash"

        # CLI: emit client snippet
        assert (
            cli_main(
                [
                    "compass",
                    "--client",
                    "antigravity",
                    "--runner",
                    "npx",
                    "--config-path",
                    "./my_compass.json",
                ]
            )
            == 0
        )
        snippet = json.loads(capsys.readouterr().out)
        assert (
            snippet["mcpServers"]["tool-compass"]["env"]["TOOL_COMPASS_CONFIG"]
            == "./my_compass.json"
        )

        # CLI: invalid --servers value returns exit 1
        assert cli_main(["compass", "--servers", "not_a_server"]) == 1
        capsys.readouterr()

    def test_compass_validation_errors(self):
        with pytest.raises(CompassOptionError, match="--mode"):
            build_compass_config(mode="nope")
        with pytest.raises(CompassOptionError, match="--embedder"):
            build_compass_config(embedder="nope")
        with pytest.raises(CompassOptionError, match="--soundboard-backend"):
            build_compass_config(soundboard_backend="nope")
        with pytest.raises(CompassOptionError, match="--inline-schemas"):
            build_compass_config(inline_schemas_top_n=11)
        with pytest.raises(CompassOptionError, match="--inline-schemas"):
            build_compass_config(inline_schemas_top_n=True)  # type: ignore[arg-type]
        with pytest.raises(CompassOptionError, match="--servers"):
            build_compass_config(servers=[""])
        with pytest.raises(CompassOptionError, match="Unknown studio server"):
            build_compass_config(servers=["bogus"])
        with pytest.raises(CompassOptionError, match="--client"):
            build_compass_client_config(client="bogus")
        with pytest.raises(CompassOptionError, match="--runner"):
            build_compass_client_config(runner="bogus")


# ---------------------------------------------------------------------------
# 4. Opt-in Real-Boundary E2E against `npx -y @mcptoolshop/tool-compass@2.6.1 serve`
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.environ.get("AUDIOBOOKER_TEST_LIVE_COMPASS", "").strip() != "1",
    reason="Set AUDIOBOOKER_TEST_LIVE_COMPASS=1 to run live npx @mcptoolshop/tool-compass@2.6.1 E2E",
)
def test_live_tool_compass_261_gateway_indexes_and_executes_audiobooker(tmp_path):
    cfg = build_compass_config(
        mode="solo",
        local=True,
        embedder="hash",
    )
    cfg["index_dir"] = str(tmp_path / "compass_db")
    cfg_path = write_compass_config_file(tmp_path / "compass_config.json", cfg)

    npx_bin = shutil.which("npx.cmd") or shutil.which("npx")
    assert npx_bin is not None, "npx binary not found on PATH"

    env = os.environ.copy()
    env["TOOL_COMPASS_CONFIG"] = cfg_path
    env["TOOL_COMPASS_DATA_DIR"] = str(tmp_path / "compass_data")

    proc = subprocess.Popen(
        [npx_bin, "-y", "@mcptoolshop/tool-compass@2.6.1", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    def _rpc(msg_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert proc.stdin is not None and proc.stdout is not None
        line = json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}) + "\n"
        proc.stdin.write(line.encode("utf-8"))
        proc.stdin.flush()
        while True:
            raw = proc.stdout.readline()
            assert raw, f"Gateway exited early: {proc.stderr.read().decode('utf-8', errors='replace') if proc.stderr else ''}"
            decoded = json.loads(raw.decode("utf-8"))
            if decoded.get("id") == msg_id:
                return decoded

    try:
        init_resp = _rpc(
            1,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "audiobooker-e2e", "version": __version__},
            },
        )
        assert "result" in init_resp
        proc.stdin.write(
            (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n").encode(
                "utf-8"
            )
        )
        proc.stdin.flush()

        # 1. compass_sync indexes all 7 audiobooker:* tools
        sync_resp = _rpc(
            2,
            "tools/call",
            {"name": "compass_sync", "arguments": {"force": True}},
        )
        sync_text = sync_resp["result"]["content"][0]["text"]
        sync_data = json.loads(sync_text)
        assert sync_data.get("total_indexed", sync_data.get("tools_indexed", 0)) == 7 or (
            "7" in sync_text and "audiobooker" in sync_text
        ), sync_text

        # 2. compass_servers ranks audiobooker #1
        servers_resp = _rpc(
            3,
            "tools/call",
            {
                "name": "compass_servers",
                "arguments": {"query": "audiobook epub multi-voice narration acx"},
            },
        )
        servers_data = json.loads(servers_resp["result"]["content"][0]["text"])
        servers_list = servers_data.get("servers") or []
        assert servers_list, servers_data
        top_server = servers_list[0]
        top_name = top_server.get("server") or top_server.get("name")
        assert top_name == "audiobooker", servers_data
        assert top_server.get("tool_count") == 7

        # 3. execute("audiobooker:audiobooker_voices", {})
        voices_resp = _rpc(
            4,
            "tools/call",
            {
                "name": "execute",
                "arguments": {
                    "tool_name": "audiobooker:audiobooker_voices",
                    "arguments": {},
                },
            },
        )
        assert not voices_resp["result"].get("isError"), voices_resp
        voices_text = voices_resp["result"]["content"][0]["text"]
        assert "af_bella" in voices_text or "af_heart" in voices_text

        # 4. execute("audiobooker:audiobooker_diagnose", {})
        diag_resp = _rpc(
            5,
            "tools/call",
            {
                "name": "execute",
                "arguments": {
                    "tool_name": "audiobooker:audiobooker_diagnose",
                    "arguments": {},
                },
            },
        )
        assert not diag_resp["result"].get("isError"), diag_resp
        diag_text = diag_resp["result"]["content"][0]["text"]
        assert "voice_engine" in diag_text
    finally:
        if proc.stdin:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if proc.stdout:
            with contextlib.suppress(OSError):
                proc.stdout.close()
        if proc.stderr:
            with contextlib.suppress(OSError):
                proc.stderr.close()
