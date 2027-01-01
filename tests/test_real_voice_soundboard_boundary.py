"""Real non-mock boundary tests against voice-soundboard >= 2.5.10 (Issue #1).

Skips via ``pytest.importorskip("voice_soundboard")`` ONLY on CI matrix legs
that deliberately omit the ``[render]`` extra (Python 3.10 / 3.11). On Python
3.12 (and local dev environments with ``[render]``), these exercise the real
installed ``voice_soundboard`` package end-to-end with zero monkeypatching of
``voice_soundboard``.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from audiobooker import AudiobookProject
from audiobooker.casting import voice_suggester as vs_mod
from audiobooker.casting.dialogue import utterances_to_script
from audiobooker.casting.voice_registry import (
    VoiceBackendIncompatibleError,
    get_available_voices,
    validate_voices,
)
from audiobooker.casting.voice_suggester import VoiceSuggester, _get_voice_info
from audiobooker.cli import main as cli_main
from audiobooker.language.profile import get_profile
from audiobooker.models import CastingTable, Chapter, Utterance, UtteranceType
from audiobooker.renderer.engine import (
    SPEAKER_CHANGE_BREAK_MS,
    _VoiceSoundboardEngine,
    render_chapter,
)


def _make_tiny_wav_bytes(sample_rate: int = 24000, duration_ms: int = 120) -> bytes:
    buf = io.BytesIO()
    n_frames = int(sample_rate * duration_ms / 1000)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x10\x00" * n_frames)
    return buf.getvalue()


class TestRealVoiceSoundboard2510Boundary:
    """End-to-end integration tests against the real voice_soundboard >= 2.5.10 wheel."""

    @pytest.fixture(autouse=True)
    def _require_real_soundboard(self):
        self.vsb = pytest.importorskip("voice_soundboard")

    def test_get_available_voices_returns_52_plus_kokoro_voices(self):
        voices = get_available_voices()
        assert len(voices) >= 52, f"Expected >= 52 Kokoro voices, got {len(voices)}"
        expected_anchors = {
            "af_bella",
            "af_heart",
            "am_michael",
            "bf_emma",
            "bm_george",
            "jf_alpha",
            "zf_xiaobei",
            "ef_dora",
            "ff_siwis",
            "hf_alpha",
            "if_sara",
            "pf_dora",
        }
        assert expected_anchors.issubset(voices)
        assert validate_voices({"af_bella", "bm_george", "jf_alpha"}) == []
        assert validate_voices({"af_bella", "not_a_real_voice_id"}) == [
            "not_a_real_voice_id"
        ]

    def test_voice_suggester_loads_runtime_metadata_for_all_52_plus_voices(
        self, monkeypatch
    ):
        monkeypatch.setattr(vs_mod, "_RUNTIME_METADATA_LOADED", False)
        monkeypatch.setattr(vs_mod, "_RUNTIME_VOICE_METADATA", {})

        vs_mod._load_runtime_voice_notes()
        assert len(vs_mod._RUNTIME_VOICE_METADATA) >= 52

        george = _get_voice_info("bm_george")
        assert george.gender == "male"
        assert george.accent == "british"
        assert george.name == "George"
        assert george.language.startswith("en")

        alpha_ja = _get_voice_info("jf_alpha")
        assert alpha_ja.gender == "female"
        assert alpha_ja.accent == "japanese"
        assert alpha_ja.language == "ja"

        # English profile prefers English Kokoro voices over non-English voices
        en_suggester = VoiceSuggester(profile=get_profile("en"))
        en_pick = en_suggester.suggest_for_speaker("Alice")
        assert en_pick.top is not None
        assert en_pick.top.voice_id.startswith(("af_", "bf_"))

        # Japanese profile prefers Japanese Kokoro voices
        ja_suggester = VoiceSuggester(profile=get_profile("ja"))
        ja_pick = ja_suggester.suggest_for_speaker("Sakura")
        assert ja_pick.top is not None
        assert ja_pick.top.voice_id.startswith(("jf_", "jm_"))

    def test_cli_diagnose_reports_real_voice_engine_cleanly(self, capsys):
        cli_main(["diagnose", "--json"])
        out = capsys.readouterr().out
        payload = json.loads(out)
        checks = {c["check"]: c for c in payload["checks"]}
        assert "voice_engine" in checks
        ve = checks["voice_engine"]
        assert ve["status"] == "ok"
        assert ve["value"] is not None and "voices available" in ve["value"]
        assert "drifted" not in json.dumps(payload).lower()

    def test_real_soundboard_mock_backend_synthesizes_multispeaker_wav(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        engine = _VoiceSoundboardEngine(backend="mock")
        assert engine.backend_name == "mock"

        script = "\n".join(
            [
                "[S1:narrator] (calm) The lantern flickered in the stone archway.",
                "[S2:alice] (excited:0.8) {speed:1.1} Did you hear that footsteps echo?",
                "[PAUSE] pause:600ms",
                "[SFX] distant thunder",
                "[S3:marcus] (whisper) Stay behind me and keep your voice low.",
            ]
        )
        voices = {
            "narrator": "bm_george",
            "alice": "af_bella",
            "marcus": "am_michael",
        }
        out_wav = tmp_path / "multispeaker.wav"
        progress_events: list[tuple[int, int]] = []

        result = engine.synthesize(
            script=script,
            voices=voices,
            output_path=out_wav,
            progress_callback=lambda cur, tot: progress_events.append((cur, tot)),
        )

        assert result.audio_path == out_wav
        assert out_wav.exists() and out_wav.stat().st_size > 44
        assert result.duration_seconds > 1.5
        # Must not pollute CWD with an unrequested ./output directory
        assert not (tmp_path / "output").exists()
        assert progress_events == [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)]

        with wave.open(str(out_wav), "rb") as wf:
            assert wf.getnchannels() == 1
            assert wf.getsampwidth() == 2
            assert wf.getframerate() == 24000
            frames = wf.getnframes()
            assert frames > int(24000 * 1.5)
            assert abs((frames / 24000.0) - result.duration_seconds) < 0.01

        # Verify speaker-change + explicit pause added real duration beyond raw words
        expected_min_breaks_s = (2 * SPEAKER_CHANGE_BREAK_MS + 600) / 1000.0
        assert result.duration_seconds > expected_min_breaks_s

    def test_render_chapter_and_project_end_to_end_with_real_soundboard(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("AUDIOBOOKER_SOUNDBOARD_BACKEND", "mock")

        book_text = (
            "Chapter 1: The Harbor\n\n"
            "The fog rolled off the cold water.\n\n"
            '"We sail at dawn," said Captain Sarah.\n\n'
            '"Not without the charts," Marcus replied.\n'
        )
        project = AudiobookProject.from_string(
            book_text, title="Harbor Watch", author="Studio Test"
        )
        project.cast("narrator", "bm_george", emotion="calm")
        project.cast("Captain Sarah", "af_bella", emotion="confident")
        project.cast("Sarah", "af_bella", emotion="confident")
        project.cast("Marcus", "am_michael", emotion="serious")
        project.compile()

        chapter_wav = tmp_path / "ch0.wav"
        rendered_path = project.render_chapter(0, chapter_wav)
        assert rendered_path == chapter_wav
        assert chapter_wav.exists()
        assert project.chapters[0].duration_seconds > 0.5

        with wave.open(str(chapter_wav), "rb") as wf:
            assert wf.getframerate() == 24000
            assert wf.getnframes() > 0

        # Also test direct render_chapter with explicit _VoiceSoundboardEngine(backend="mock")
        ch = Chapter(index=0, title="Direct", raw_text="Hello.")
        ch.utterances = [
            Utterance(
                speaker="narrator",
                text="A quiet morning by the sea.",
                utterance_type=UtteranceType.NARRATION,
            ),
            Utterance(
                speaker="narrator",
                text="pause:400ms",
                utterance_type=UtteranceType.PAUSE,
            ),
            Utterance(
                speaker="Sarah",
                text="All hands on deck!",
                utterance_type=UtteranceType.DIALOGUE,
                emotion="excited",
            ),
        ]
        casting = CastingTable()
        casting.cast("narrator", "bm_george")
        casting.cast("Sarah", "af_bella")
        assert "[PAUSE]" in utterances_to_script(ch.utterances, casting)

        direct_wav = tmp_path / "direct.wav"
        render_chapter(
            ch,
            casting,
            direct_wav,
            engine=_VoiceSoundboardEngine(backend="mock"),
        )
        assert direct_wav.exists()
        assert ch.duration_seconds > 0.5


class TestVoiceSoundboardHttpEndpointAndCompatibility:
    """Tests for VOICE_SOUNDBOARD_TTS_URL HTTP TTS mode and catalog error guards."""

    def test_http_tts_endpoint_raw_wav_and_json_base64(self, tmp_path):
        requests_seen: list[dict] = []
        wav_fixture = _make_tiny_wav_bytes(sample_rate=24000, duration_ms=100)

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                auth = self.headers.get("Authorization")
                requests_seen.append({"path": self.path, "auth": auth, "body": body})

                if self.path == "/json":
                    resp = json.dumps(
                        {
                            "audio_bytes_base64": base64.b64encode(wav_fixture).decode(
                                "ascii"
                            ),
                            "sample_rate": 24000,
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(resp)))
                    self.end_headers()
                    self.wfile.write(resp)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav_fixture)))
                    self.end_headers()
                    self.wfile.write(wav_fixture)

            def log_message(self, format, *args):  # noqa: A002
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1. Binary WAV response with loopback Bearer token
            eng_bin = _VoiceSoundboardEngine(
                tts_url=f"http://127.0.0.1:{port}/wav",
                tts_token="loopback-test-secret",
            )
            wav_out = tmp_path / "http_bin.wav"
            res_bin = eng_bin.synthesize(
                script="[S1:narrator] First line.\n[S2:alice] (happy) Second line.",
                voices={"narrator": "bm_george", "alice": "af_bella"},
                output_path=wav_out,
            )
            assert res_bin.audio_path == wav_out
            assert res_bin.duration_seconds > 0.8  # 2 * 0.1s + 0.75s speaker break

            # 2. JSON base64 response
            eng_json = _VoiceSoundboardEngine(tts_url=f"http://127.0.0.1:{port}/json")
            wav_json = tmp_path / "http_json.wav"
            res_json = eng_json.synthesize(
                script="Plain preview line.",
                voices={"narrator": "af_heart"},
                output_path=wav_json,
            )
            assert res_json.audio_path == wav_json
            assert res_json.duration_seconds > 0.05

            assert len(requests_seen) == 3
            assert requests_seen[0]["auth"] == "Bearer loopback-test-secret"
            assert requests_seen[0]["body"]["voice"] == "bm_george"
            assert requests_seen[1]["body"]["voice"] == "af_bella"
            assert requests_seen[1]["body"]["emotion"] == "happy"
        finally:
            server.shutdown()
            server.server_close()

    def test_http_tts_refuses_bearer_token_over_remote_cleartext_http(
        self, monkeypatch
    ):
        monkeypatch.delenv("VOICE_SOUNDBOARD_ALLOW_INSECURE_HTTP", raising=False)
        with pytest.raises(ValueError, match="VOICE_SOUNDBOARD_TTS_TOKEN"):
            _VoiceSoundboardEngine(
                tts_url="http://tts.example.com/v1/speak",
                tts_token="secret-token",
            )

    def test_http_tts_rejects_non_http_scheme(self):
        with pytest.raises(ValueError, match="Invalid VOICE_SOUNDBOARD_TTS_URL"):
            _VoiceSoundboardEngine(tts_url="file:///etc/passwd")

    def test_empty_voices_mapping_raises_incompatible_error(self, monkeypatch):
        import sys
        import types

        fake_pkg = types.ModuleType("voice_soundboard")
        fake_pkg.__path__ = []
        fake_voices = types.ModuleType("voice_soundboard.compiler.voices")
        fake_voices.VOICES = {}  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "voice_soundboard", fake_pkg)
        monkeypatch.setitem(
            sys.modules, "voice_soundboard.compiler", types.ModuleType("voice_soundboard.compiler")
        )
        monkeypatch.setitem(sys.modules, "voice_soundboard.compiler.voices", fake_voices)

        with pytest.raises(VoiceBackendIncompatibleError, match="empty VOICES"):
            get_available_voices()

    def test_voice_registry_fallback_and_import_error_edges(self, monkeypatch):
        import builtins
        import importlib.util
        import sys
        import types

        from audiobooker.casting import voice_registry as vr_mod
        from audiobooker.casting.voice_registry import VoiceBackendUnavailableError

        # 1. _voice_backend_installed() cached=None and find_spec branches
        monkeypatch.setitem(sys.modules, "voice_soundboard", None)
        assert vr_mod._voice_backend_installed() is False
        assert vr_mod._is_stubbed_parent_package() is False

        monkeypatch.delitem(sys.modules, "voice_soundboard", raising=False)
        monkeypatch.setattr(
            importlib.util, "find_spec", lambda _name: object()
        )
        assert vr_mod._voice_backend_installed() is True

        def _boom_spec(_name):
            raise ValueError("corrupt spec")

        monkeypatch.setattr(importlib.util, "find_spec", _boom_spec)
        assert vr_mod._voice_backend_installed() is False

        # 2. Missing VOICES attribute on module -> VoiceBackendIncompatibleError
        bare_mod = types.ModuleType("voice_soundboard.compiler.voices")
        with pytest.raises(VoiceBackendIncompatibleError, match="cannot import name 'VOICES'"):
            vr_mod._extract_valid_voices_mapping(
                bare_mod, "voice_soundboard.compiler.voices"
            )

        # 3. ImportError (non-ModuleNotFoundError) when backend not installed vs installed
        real_import = builtins.__import__

        def _import_err_primary(name, *args, **kwargs):
            if name == "voice_soundboard.compiler.voices":
                raise ImportError("broken symbol in compiler.voices")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import_err_primary)
        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: False)
        with pytest.raises(VoiceBackendUnavailableError):
            vr_mod.load_soundboard_voices()

        # 4. compiler.voices missing -> fallback to legacy config raising ImportError
        def _import_legacy_err(name, *args, **kwargs):
            if name == "voice_soundboard.compiler.voices":
                raise ModuleNotFoundError(
                    "No module named 'voice_soundboard.compiler.voices'",
                    name="voice_soundboard.compiler.voices",
                )
            if name == "voice_soundboard.config":
                raise ImportError("legacy config broken")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import_legacy_err)
        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: True)
        with pytest.raises(VoiceBackendIncompatibleError, match="legacy config broken"):
            vr_mod.load_soundboard_voices()

        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: False)
        # Need primary fallback to proceed only when installed during primary check,
        # then uninstalled during legacy check:
        states = iter([True, False])
        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: next(states))
        with pytest.raises(VoiceBackendUnavailableError):
            vr_mod.load_soundboard_voices()

        # 5. Both submodules missing when backend not installed on second check
        def _import_both_missing(name, *args, **kwargs):
            if name in ("voice_soundboard.compiler.voices", "voice_soundboard.config"):
                raise ModuleNotFoundError(f"No module named {name!r}", name=name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import_both_missing)
        states2 = iter([True, False])
        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: next(states2))
        with pytest.raises(VoiceBackendUnavailableError):
            vr_mod.load_soundboard_voices()

        # 6. compiler.voices missing -> legacy voice_soundboard.config happy-path fallback
        legacy_cfg = types.ModuleType("voice_soundboard.config")
        legacy_cfg.VOICES = {"af_bella": {"name": "Bella"}, "bm_george": {"name": "George"}}  # type: ignore[attr-defined]

        def _import_legacy_ok(name, *args, **kwargs):
            if name == "voice_soundboard.compiler.voices":
                raise ModuleNotFoundError(
                    "No module named 'voice_soundboard.compiler.voices'",
                    name="voice_soundboard.compiler.voices",
                )
            if name == "voice_soundboard.config":
                return legacy_cfg
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _import_legacy_ok)
        monkeypatch.setattr(vr_mod, "_voice_backend_installed", lambda: True)
        loaded = vr_mod.load_soundboard_voices()
        assert set(loaded.keys()) == {"af_bella", "bm_george"}

    def test_http_tts_audio_url_audio_path_stereo_downmix_and_errors(self, tmp_path):
        from audiobooker.renderer.engine import _decode_wav_bytes_to_mono_pcm16

        # Invalid RIFF header rejected
        with pytest.raises(ValueError, match="not a valid RIFF/WAVE"):
            _decode_wav_bytes_to_mono_pcm16(b"NOT_A_WAV_FILE")

        # Stereo 16-bit WAV downmixed cleanly to mono 16-bit
        stereo_buf = io.BytesIO()
        with wave.open(stereo_buf, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(b"\x20\x00\x40\x00" * 2205)
        stereo_bytes = stereo_buf.getvalue()
        pcm, sr = _decode_wav_bytes_to_mono_pcm16(stereo_bytes)
        assert sr == 22050
        assert len(pcm) == 2205 * 2

        local_wav = tmp_path / "sidecar_out.wav"
        local_wav.write_bytes(stereo_bytes)

        class _EdgeHandler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(stereo_bytes)))
                self.end_headers()
                self.wfile.write(stereo_bytes)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if self.path == "/by-url":
                    host, port_num = self.server.server_address
                    payload = json.dumps(
                        {"audio_url": f"http://{host}:{port_num}/download.wav"}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/by-path":
                    payload = json.dumps({"audio_path": str(local_wav)}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                elif self.path == "/empty-json":
                    payload = b"{}"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                else:
                    err = b"synthesis backend overloaded"
                    self.send_response(503)
                    self.send_header("Content-Type", "text/plain")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)

            def log_message(self, format, *args):  # noqa: A002
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), _EdgeHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            eng_url = _VoiceSoundboardEngine(tts_url=f"http://127.0.0.1:{port}/by-url")
            res_url = eng_url.synthesize(
                script="[S1:narrator] URL fetch test.",
                voices={"narrator": "af_bella"},
                output_path=tmp_path / "via_url.wav",
            )
            assert res_url.duration_seconds > 0.05

            eng_path = _VoiceSoundboardEngine(tts_url=f"http://127.0.0.1:{port}/by-path")
            res_path = eng_path.synthesize(
                script="[S1:narrator] Path read test.",
                voices={"narrator": "af_bella"},
                output_path=tmp_path / "via_path.wav",
            )
            assert res_path.duration_seconds > 0.05

            eng_empty = _VoiceSoundboardEngine(
                tts_url=f"http://127.0.0.1:{port}/empty-json"
            )
            with pytest.raises(RuntimeError, match="missing 'audio_bytes_base64'"):
                eng_empty.synthesize(
                    script="[S1:narrator] Missing field.",
                    voices={"narrator": "af_bella"},
                    output_path=tmp_path / "fail1.wav",
                )

            eng_503 = _VoiceSoundboardEngine(tts_url=f"http://127.0.0.1:{port}/fail")
            with pytest.raises(RuntimeError, match="HTTP 503"):
                eng_503.synthesize(
                    script="[S1:narrator] Server error.",
                    voices={"narrator": "af_bella"},
                    output_path=tmp_path / "fail2.wav",
                )
        finally:
            server.shutdown()
            server.server_close()

@pytest.mark.parametrize("stdlib_only", [False, True])
def test_float_pcm_downmix_and_invalid_frames(monkeypatch, stdlib_only):
    import struct
    import sys
    from audiobooker.renderer.engine import _float_pcm_to_int16_le

    if stdlib_only:
        monkeypatch.setitem(sys.modules, "numpy", None)
    assert _float_pcm_to_int16_le([]) == b""
    assert _float_pcm_to_int16_le([1, -1]) == struct.pack("<hh", 32767, -32767)
    assert _float_pcm_to_int16_le([[1, -1], [0.5, 0.5]]) == struct.pack("<hh", 0, 16383)
    for value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="Non-finite"):
            _float_pcm_to_int16_le([[value, 0]])
    with pytest.raises(ValueError, match="mono or stereo"):
        _float_pcm_to_int16_le([[1, 2, 3]])


@pytest.mark.parametrize("rates", [(24000, 48000), (48000, 24000)])
def test_mixed_turns_write_one_timebase(tmp_path, monkeypatch, rates):
    import struct

    engine = _VoiceSoundboardEngine(tts_url="http://127.0.0.1:8888")
    chunks = iter((struct.pack("<h", level) * (rate // 100), rate)
                  for rate, level in zip(rates, (100, -100)))
    monkeypatch.setattr(engine, "_synthesize_turn", lambda **kwargs: next(chunks))
    path = tmp_path / "mix.wav"
    engine.synthesize(
        "[S1:narrator] First.\n[PAUSE] pause:100ms\n[S1:narrator] Second.",
        {"narrator": "fixture"}, path,
    )
    with wave.open(str(path), "rb") as wav:
        assert wav.getframerate() == 48000
        assert wav.getnchannels() == 1
        assert wav.getnframes() == 5760
        assert wav.readframes(480) == struct.pack("<h", 100) * 480
        assert wav.readframes(4800) == bytes(9600)
        assert wav.readframes(480) == struct.pack("<h", -100) * 480
