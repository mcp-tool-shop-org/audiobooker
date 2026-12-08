"""Deterministic offline corpus + mutation tests exercising the PythonAtheris fuzz targets.

Exercises `fuzz/fuzz_parsers.py`, `fuzz/fuzz_dialogue_and_review.py`, and
`fuzz/fuzz_config_and_cli.py` without requiring the native Linux Atheris wheel.
"""

from __future__ import annotations

import hashlib
import math
import random
import struct
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _OfflineFuzzedDataProvider:
    """Deterministic cross-platform substitute for ``atheris.FuzzedDataProvider``."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def remaining_bytes(self) -> int:
        return max(0, len(self._data) - self._pos)

    def _next_bytes(self, count: int) -> bytes:
        if count <= 0:
            return b""
        chunk = self._data[self._pos : self._pos + count]
        self._pos = min(len(self._data), self._pos + count)
        if len(chunk) < count:
            chunk = chunk + b"\x00" * (count - len(chunk))
        return chunk

    def ConsumeBytes(self, count: int) -> bytes:
        if count <= 0 or self._pos >= len(self._data):
            return b""
        take = min(count, len(self._data) - self._pos)
        out = self._data[self._pos : self._pos + take]
        self._pos += take
        return out

    def ConsumeBool(self) -> bool:
        b = self._next_bytes(1)[0]
        return (b & 1) == 1

    def ConsumeIntInRange(self, low: int, high: int) -> int:
        if low >= high:
            return low
        raw = int.from_bytes(self._next_bytes(4), "little", signed=False)
        return low + (raw % (high - low + 1))

    def ConsumeFloat(self) -> float:
        raw = self._next_bytes(8)
        val = struct.unpack("<d", raw)[0]
        return val

    def ConsumeFloatInRange(self, low: float, high: float) -> float:
        if low >= high:
            return low
        raw = int.from_bytes(self._next_bytes(4), "little", signed=False)
        frac = raw / 0xFFFFFFFF
        return low + frac * (high - low)

    def ConsumeUnicodeNoSurrogates(self, max_length: int) -> str:
        if max_length <= 0 or self._pos >= len(self._data):
            return ""
        raw_len = self.ConsumeIntInRange(0, min(max_length, max(1, self.remaining_bytes())))
        raw = self.ConsumeBytes(raw_len)
        text = raw.decode("utf-8", errors="replace")
        # Strip any surrogate codepoints just in case.
        return "".join(ch for ch in text if not (0xD800 <= ord(ch) <= 0xDFFF))

    def PickValueInList(self, items: list):
        if not items:
            raise ValueError("Cannot pick from empty list")
        idx = self.ConsumeIntInRange(0, len(items) - 1)
        return items[idx]


def _install_offline_atheris_shim() -> None:
    if "atheris" not in sys.modules:
        shim = types.ModuleType("atheris")
        shim.FuzzedDataProvider = _OfflineFuzzedDataProvider  # type: ignore[attr-defined]
        sys.modules["atheris"] = shim


_install_offline_atheris_shim()

from fuzz import fuzz_config_and_cli, fuzz_dialogue_and_review, fuzz_parsers  # noqa: E402

fuzz_parsers.atheris = sys.modules["atheris"]
fuzz_dialogue_and_review.atheris = sys.modules["atheris"]
fuzz_config_and_cli.atheris = sys.modules["atheris"]


_ADVERSARIAL_PAYLOADS: list[bytes] = [
    b"",
    b"\x00" * 16,
    b"\xff\xfe\x00<\x00p\x00>\x00H\x00i\x00<\x00/\x00p\x00>",
    b"\xff\xfe\x00",  # truncated UTF-16 BOM
    b"\xef\xbb\xbf\xd8\x00",  # UTF-8 BOM followed by invalid continuation byte
    b"\xef\xbb\xbfChapter 1: Beginning\n\"Hello!\" said Alice.\n",
    b"---\ntitle: Test\nauthor: A: B\n---\n# Intro\n\nBody text $50.00 in 1980s.",
    b"*** START OF THE PROJECT GUTENBERG EBOOK TEST ***\n" + b"word " * 250 + b"\n*** END OF THE PROJECT GUTENBERG EBOOK TEST ***",
    b"\x02FOOTNOTE_START\x02secret\x02FOOTNOTE_END\x02<script>alert(1)</script><aside class='footnote'>note</aside><p>Hi</p>",
    b"=== Chapter 1 === [id:c1]\n@Alice (happy)\n\"Hello\"\n\n@Bob (old) (new)\n\\@escaped\n",
    b"[Alice|angry] \"Stop!\" she shouted.\n(whisper:0.4) \"Quiet.\"\n\xe2\x80\x94S\xc3\xad \xe2\x80\x94respondi\xc3\xb3 \xc3\xa9l\xe2\x80\x94. Vamos.\n",
    b"tts_engine = 'evil'\ncompile_workers = 999\noutput_format = 'opus'\n",
    b"global_speed = nan\ncompile_workers = true\nemotion_confidence_threshold = -1.0\n",
    b"PK\x03\x04corrupt_zip_header_trailing_garbage",
    b"../../etc/passwd\x00evil",
    "Jos\u00e9\u00a0\u200b\ufeff  e\u0301".encode("utf-8"),
    b'{"input_i": "-20.1", "input_tp": "-3.5"} trailing mean_volume: -19.5 dB Noise floor dB: -70.0',
]


def _seeded_mutations(seed: int, count: int) -> list[bytes]:
    rng = random.Random(seed)
    out: list[bytes] = []
    for i in range(count):
        base = bytearray(rng.choice(_ADVERSARIAL_PAYLOADS))
        if not base:
            base = bytearray(rng.randbytes(32))
        else:
            for _ in range(rng.randint(1, 4)):
                op = rng.randint(0, 2)
                if op == 0 and len(base) > 0:
                    base[rng.randrange(len(base))] = rng.randint(0, 255)
                elif op == 1:
                    pos = rng.randint(0, len(base))
                    base[pos:pos] = rng.randbytes(rng.randint(1, 16))
                elif op == 2 and len(base) > 2:
                    pos = rng.randrange(len(base))
                    del base[pos : pos + rng.randint(1, min(8, len(base) - pos))]
        # Prefix mode selector byte deterministically across all modes.
        mode_byte = bytes([i % 5])
        out.append(mode_byte + bytes(base[:1536]))
    return out


@pytest.mark.parametrize("payload", _ADVERSARIAL_PAYLOADS)
def test_fuzz_parsers_adversarial_corpus(payload: bytes) -> None:
    """Every adversarial seed executes cleanly across all parser fuzz modes."""
    for mode in range(5):
        fuzz_parsers.TestOneInput(bytes([mode]) + payload)


@pytest.mark.parametrize("payload", _ADVERSARIAL_PAYLOADS)
def test_fuzz_dialogue_and_review_adversarial_corpus(payload: bytes) -> None:
    """Every adversarial seed executes cleanly across dialogue/review/metadata modes."""
    for mode in range(4):
        fuzz_dialogue_and_review.TestOneInput(bytes([mode]) + payload)


@pytest.mark.parametrize("payload", _ADVERSARIAL_PAYLOADS)
def test_fuzz_config_and_cli_adversarial_corpus(payload: bytes) -> None:
    """Every adversarial seed executes cleanly across config/model/CLI modes."""
    for mode in range(4):
        fuzz_config_and_cli.TestOneInput(bytes([mode]) + payload)


def test_deterministic_mutation_sweep_parsers() -> None:
    """Deterministic mutation sweep over fuzz_parsers."""
    for sample in _seeded_mutations(seed=20261208, count=150):
        fuzz_parsers.TestOneInput(sample)


def test_deterministic_mutation_sweep_dialogue_and_review() -> None:
    """Deterministic mutation sweep over fuzz_dialogue_and_review."""
    for sample in _seeded_mutations(seed=20261209, count=150):
        fuzz_dialogue_and_review.TestOneInput(sample)


def test_deterministic_mutation_sweep_config_and_cli() -> None:
    """Deterministic mutation sweep over fuzz_config_and_cli."""
    for sample in _seeded_mutations(seed=20261210, count=150):
        fuzz_config_and_cli.TestOneInput(sample)


def test_nan_and_infinity_duration_safety() -> None:
    """Non-finite floats in duration helpers must not raise ValueError/OverflowError."""
    from audiobooker.renderer.output import _itunes_duration, generate_chapter_metadata

    for bad in (float("nan"), float("inf"), float("-inf"), -5.0):
        assert _itunes_duration(bad) == "00:00:00"
        meta = generate_chapter_metadata([(Path("ch.wav"), "Ch", bad)], chapter_pause_ms=0)
        assert "END=0" in meta or "START=0" in meta
    assert math.isfinite(0.0)
    assert hashlib.sha256(b"fuzz").hexdigest()
