"""Atheris fuzz harness for Audiobooker CPU-only text, HTML/EPUB, ZIP, and normalizer parsers.

Run continuously on Linux with Atheris:
    python fuzz/fuzz_parsers.py -max_total_time=60
"""

from __future__ import annotations

import os
import sys
import tempfile
import zipfile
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
        from audiobooker.language.profile import available_profiles, get_profile
        from audiobooker.nlp.normalizer import (
            expand_abbreviations,
            normalize,
            normalize_currency,
            normalize_numbers,
        )
        from audiobooker.parser.epub import (
            HTMLTextExtractor,
            _decode_item_content,
            _strip_sentinels,
        )
        from audiobooker.parser.text import (
            extract_frontmatter,
            split_into_chapters,
            strip_gutenberg_boilerplate,
        )
        from audiobooker.parser.text_cleaners import (
            DEFAULT_CLEANERS,
            MARKDOWN_CLEANERS,
            apply_pronunciation_overrides,
            clean_text,
            strip_markdown_inline,
            strip_page_numbers,
        )
        from audiobooker.parser.zip_guard import check_zip_safety
else:
    from audiobooker.language.profile import available_profiles, get_profile
    from audiobooker.nlp.normalizer import (
        expand_abbreviations,
        normalize,
        normalize_currency,
        normalize_numbers,
    )
    from audiobooker.parser.epub import (
        HTMLTextExtractor,
        _decode_item_content,
        _strip_sentinels,
    )
    from audiobooker.parser.text import (
        extract_frontmatter,
        split_into_chapters,
        strip_gutenberg_boilerplate,
    )
    from audiobooker.parser.text_cleaners import (
        DEFAULT_CLEANERS,
        MARKDOWN_CLEANERS,
        apply_pronunciation_overrides,
        clean_text,
        strip_markdown_inline,
        strip_page_numbers,
    )
    from audiobooker.parser.zip_guard import check_zip_safety

_PROFILES = tuple(sorted(available_profiles()))
_MAX_TEXT_LEN = 2048


def TestOneInput(data: bytes) -> None:
    """Exercise text/chapter/HTML/ZIP/normalizer parsers with Atheris fuzzed input."""
    if atheris is None:
        raise RuntimeError("atheris (or an offline FuzzedDataProvider shim) is required")

    fdp = atheris.FuzzedDataProvider(data)
    mode = fdp.ConsumeIntInRange(0, 4)

    if mode == 0:
        # Chapter splitting across language profiles and custom regex delimiters
        text = fdp.ConsumeUnicodeNoSurrogates(_MAX_TEXT_LEN)
        lang = fdp.PickValueInList(list(_PROFILES))
        profile = get_profile(lang)
        use_custom_delim = fdp.ConsumeBool()
        delim = fdp.ConsumeUnicodeNoSurrogates(64) if use_custom_delim else None
        extract_frontmatter(text)
        strip_gutenberg_boilerplate(text)
        try:
            chapters = split_into_chapters(text, delimiter_pattern=delim, profile=profile)
            for title, content in chapters:
                assert isinstance(title, str) and isinstance(content, str)
        except ValueError:
            # Invalid custom regex delimiter must raise ValueError cleanly.
            if not use_custom_delim:
                raise
    elif mode == 1:
        # Text cleaning + markdown stripping + pronunciation overrides
        text = fdp.ConsumeUnicodeNoSurrogates(_MAX_TEXT_LEN)
        use_md = fdp.ConsumeBool()
        cleaned = clean_text(text, MARKDOWN_CLEANERS if use_md else DEFAULT_CLEANERS)
        assert isinstance(cleaned, str)
        strip_markdown_inline(text)
        strip_page_numbers(text)
        k1 = fdp.ConsumeUnicodeNoSurrogates(32)
        v1 = fdp.ConsumeUnicodeNoSurrogates(32)
        if k1:
            apply_pronunciation_overrides(cleaned, {k1: v1}, protected_names={"narrator"})
    elif mode == 2:
        # HTML/EPUB extraction + byte decoding + sentinel stripping
        raw = fdp.ConsumeBytes(1024)
        decoded = _decode_item_content(raw, "fuzz_item.xhtml")
        extractor = HTMLTextExtractor()
        extractor.feed(decoded)
        extractor.close()
        extracted = extractor.get_text()
        safe = _strip_sentinels(extracted)
        assert "\x02" not in safe
        assert "FOOTNOTE_START" not in safe
        assert "FOOTNOTE_START" not in _strip_sentinels(decoded)
    elif mode == 3:
        # TTS text normalizer (abbreviations, currency, numbers, years, ordinals)
        text = fdp.ConsumeUnicodeNoSurrogates(1024)
        expand_abbreviations(text)
        normalize_currency(text)
        normalize_numbers(text)
        out = normalize(text)
        assert isinstance(out, str)
    else:
        # ZIP bomb guard on both raw malformed bytes and crafted central directories
        raw = fdp.ConsumeBytes(1024)
        as_zip = fdp.ConsumeBool()
        with tempfile.TemporaryDirectory() as tmp:
            arc_path = Path(tmp) / "fuzz.epub"
            if as_zip:
                with zipfile.ZipFile(arc_path, "w") as zf:
                    entry_name = fdp.ConsumeUnicodeNoSurrogates(32).replace("\x00", "") or "ch1.xhtml"
                    zf.writestr(entry_name, raw)
            else:
                arc_path.write_bytes(raw)
            try:
                check_zip_safety(arc_path, label="EPUB", max_entries=8, max_total_uncompressed=4096)
            except ValueError:
                pass


def main() -> None:
    if atheris is None:
        raise RuntimeError("atheris is required to run fuzz_parsers.py")
    atheris.Setup(sys.argv, TestOneInput)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
