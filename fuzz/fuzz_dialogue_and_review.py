"""Atheris fuzz harness for dialogue compilation, review round-trip, speaker keys, and output metadata.

Run continuously on Linux with Atheris:
    python fuzz/fuzz_dialogue_and_review.py -max_total_time=60
"""

from __future__ import annotations

import math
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
        from audiobooker.casting.dialogue import (
            compile_chapter,
            compile_report,
            detect_dialogue,
            is_valid_speaker_name,
            parse_emotion_tag,
            parse_inline_override,
            utterances_to_script,
        )
        from audiobooker.language.profile import available_profiles, get_profile
        from audiobooker.models import (
            CastingTable,
            Chapter,
            _validated_path,
            normalize_speaker_key,
        )
        from audiobooker.project import AudiobookProject
        from audiobooker.renderer.output import (
            _escape_concat_path,
            _escape_ffmpeg_metadata,
            _itunes_duration,
            _parse_astats_floor_db,
            _parse_loudnorm_json,
            _parse_volumedetect_mean_db,
            generate_chapter_metadata,
        )
        from audiobooker.review import (
            _classify_malformed_tag,
            _escape_body_line,
            _unescape_body_line,
            import_reviewed,
        )
        from audiobooker.shell_quote import quote_arg
else:
    from audiobooker.casting.dialogue import (
        compile_chapter,
        compile_report,
        detect_dialogue,
        is_valid_speaker_name,
        parse_emotion_tag,
        parse_inline_override,
        utterances_to_script,
    )
    from audiobooker.language.profile import available_profiles, get_profile
    from audiobooker.models import (
        CastingTable,
        Chapter,
        _validated_path,
        normalize_speaker_key,
    )
    from audiobooker.project import AudiobookProject
    from audiobooker.renderer.output import (
        _escape_concat_path,
        _escape_ffmpeg_metadata,
        _itunes_duration,
        _parse_astats_floor_db,
        _parse_loudnorm_json,
        _parse_volumedetect_mean_db,
        generate_chapter_metadata,
    )
    from audiobooker.review import (
        _classify_malformed_tag,
        _escape_body_line,
        _unescape_body_line,
        import_reviewed,
    )
    from audiobooker.shell_quote import quote_arg

_PROFILES = tuple(sorted(available_profiles()))


def TestOneInput(data: bytes) -> None:
    """Exercise dialogue, review, speaker-key, and FFmpeg/RSS metadata parsers."""
    if atheris is None:
        raise RuntimeError("atheris (or an offline FuzzedDataProvider shim) is required")

    fdp = atheris.FuzzedDataProvider(data)
    mode = fdp.ConsumeIntInRange(0, 3)

    if mode == 0:
        # Emotion tags, inline overrides, dialogue detection, and chapter compile
        text = fdp.ConsumeUnicodeNoSurrogates(1536)
        lang = fdp.PickValueInList(list(_PROFILES))
        profile = get_profile(lang)
        include_single = fdp.ConsumeBool()
        parse_emotion_tag(text)
        parse_inline_override(text)
        detect_dialogue(text, include_single_quotes=include_single, profile=profile)
        ch = Chapter(index=0, title="Fuzz", raw_text=text)
        casting = CastingTable()
        utterances = compile_chapter(ch, casting=casting, profile=profile)
        ch.utterances = utterances
        compile_report([ch], casting)
        utterances_to_script(utterances)
    elif mode == 1:
        # Speaker key normalization idempotence + path traversal guard
        name = fdp.ConsumeUnicodeNoSurrogates(256)
        k1 = normalize_speaker_key(name)
        k2 = normalize_speaker_key(k1)
        assert k1 == k2
        is_valid_speaker_name(name, CastingTable())
        quote_arg(name)
        try:
            _validated_path(name)
        except ValueError:
            pass
    elif mode == 2:
        # Review script import + malformed tag classification + escaping
        review_text = fdp.ConsumeUnicodeNoSurrogates(1536)
        _classify_malformed_tag(review_text[:128])
        escaped = _escape_body_line(review_text[:128])
        _unescape_body_line(escaped)

        project = AudiobookProject(title="Fuzz Book", author="Fuzzer")
        project.chapters = [Chapter(index=0, title="Chapter 1", raw_text="Hello.")]
        with tempfile.TemporaryDirectory() as tmp:
            rev_path = Path(tmp) / "fuzz_review.txt"
            rev_path.write_text(review_text, encoding="utf-8", errors="replace")
            try:
                stats = import_reviewed(project, rev_path)
                assert isinstance(stats, dict)
            except ValueError:
                pass
    else:
        # FFmpeg metadata escaping / chapter metadata / loudnorm & astats stderr parsers
        text = fdp.ConsumeUnicodeNoSurrogates(1024)
        _escape_ffmpeg_metadata(text)
        _escape_concat_path(text)
        _parse_loudnorm_json(text)
        _parse_volumedetect_mean_db(text)
        _parse_astats_floor_db(text)
        dur = fdp.ConsumeFloat()
        _itunes_duration(dur)
        safe_dur = dur if (math.isfinite(dur) and 0 < dur < 1e7) else 1.0
        meta = generate_chapter_metadata([(Path("ch0.wav"), text[:128], safe_dur)])
        assert meta.startswith(";FFMETADATA1")


def main() -> None:
    if atheris is None:
        raise RuntimeError("atheris is required to run fuzz_dialogue_and_review.py")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
