"""Session 6 coverage top-up — reaches the branches the earlier s6 suites
(test_s6_parser / test_s6_casting / test_s6_nlp) leave uncovered.

Pure, fast, in-memory. No network / TTS / ffmpeg. EPUBs are built with
ebooklib (installed). These tests deliberately exercise edge branches:
EPUB decode/nav/footnote/cover/encoding paths, raya + split-quote dialogue
attribution, SpeakerResolver alias/merge edges, and text/text_cleaners
heading / Gutenberg / folder / lexicon corner cases.
"""

from __future__ import annotations

from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# ebooklib availability (installed here; guard kept for honesty)
# ---------------------------------------------------------------------------


def _has_ebooklib() -> bool:
    try:
        import ebooklib  # noqa: F401
        return True
    except ImportError:
        return False


requires_ebooklib = pytest.mark.skipif(
    not _has_ebooklib(), reason="ebooklib not installed"
)


# ===========================================================================
# epub.py — decode / sentinel / extractor branches
# ===========================================================================


class TestEpubDecodeAndExtractor:
    def test_decode_replacement_char_warns(self, caplog):
        import logging
        from audiobooker.parser.epub import _decode_item_content

        # Latin-1 byte 0xff is not valid UTF-8 -> replacement char introduced.
        bad = "café".encode("latin-1")  # 0xe9 -> replacement under utf-8
        with caplog.at_level(logging.WARNING, logger="audiobooker.parser"):
            out = _decode_item_content(bad, "ch.xhtml")
        assert "�" in out
        assert any("replacement" in r.getMessage().lower() for r in caplog.records)

    def test_looks_like_note_marker_empty_is_true(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        # Content that strips to empty -> treated as a note marker (line 199).
        assert HTMLTextExtractor._looks_like_note_marker("   ") is True

    def test_looks_like_note_marker_letters_false(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        assert HTMLTextExtractor._looks_like_note_marker("st") is False
        assert HTMLTextExtractor._looks_like_note_marker("12") is True

    def test_cell_separator_appends_comma(self):
        from audiobooker.parser.epub import html_to_text

        # Two cells with content, no source whitespace -> ", " join (223-231).
        html = "<table><tr><td>Ann</td><td>Bob</td></tr></table>"
        assert "Ann, Bob" in html_to_text(html)

    def test_aside_without_note_token_is_kept(self):
        from audiobooker.parser.epub import html_to_text

        # <aside> carrying no note token is a callout kept as body (line 283).
        html = "<p>Body.</p><aside>A sidebar callout here.</aside>"
        text = html_to_text(html, footnote_behavior="skip")
        assert "sidebar callout" in text

    def test_nested_footnote_spans_keep_explicit(self):
        from audiobooker.parser.epub import html_to_text

        # Outer explicit noteref, inner sup -> nested open keeps span explicit
        # (lines 290-291) and the whole span is dropped under skip.
        html = (
            "<p>Lead.<aside epub:type=\"footnote\">outer "
            "<sup>inner</sup> note</aside> trail.</p>"
        )
        text = html_to_text(html, footnote_behavior="skip")
        assert "outer" not in text and "Lead." in text and "trail." in text

    def test_void_skip_endtag_returns(self):
        from audiobooker.parser.epub import html_to_text

        # A stray </meta> end tag must be ignored (line 299-300), body kept.
        html = "<p>Kept body here.</p></meta>"
        assert "Kept body here." in html_to_text(html)

    def test_unterminated_row_closed_in_get_text(self):
        from audiobooker.parser.epub import html_to_text

        # A <td> with content but no </tr> leaves _row_has_cell set so
        # get_text() force-terminates the row (line 406).
        html = "<table><tr><td>Lonely cell"
        text = html_to_text(html)
        assert "Lonely cell" in text

    def test_feed_exception_falls_back_to_tag_strip(self, monkeypatch):
        from audiobooker.parser import epub as epub_mod

        # Force extractor.feed to raise -> tag-strip fallback (523-528).
        def boom(self, data):
            raise RuntimeError("parser blew up")

        monkeypatch.setattr(epub_mod.HTMLTextExtractor, "feed", boom)
        out = epub_mod.html_to_text("<p>Fallback words survive</p>")
        assert "Fallback words survive" in out

    def test_stats_capture_skip_and_asides(self):
        from audiobooker.parser.epub import html_to_text

        stats: dict = {}
        html = (
            "<p>Body.</p><script>var x=1;</script>"
            "<aside>kept callout</aside>"
        )
        html_to_text(html, footnote_behavior="skip", stats=stats)
        assert "asides-kept" in stats
        assert stats["asides-kept"] >= 1


class TestComposeTitleBadPattern:
    def test_compose_title_skips_bad_regex(self):
        from audiobooker.parser.epub import _compose_extracted_title
        from audiobooker.language.profile import LanguageProfile

        # A profile whose chapter pattern is an invalid regex is skipped via
        # the re.error continue (lines 558-559); title returned verbatim.
        prof = LanguageProfile(
            code="xx",
            name="Bad",
            chapter_patterns=("(unbalanced",),
            scene_break_patterns=(),
        )
        assert _compose_extracted_title("Some Heading", prof) == "Some Heading"


class TestFlattenTocException:
    def test_flatten_toc_malformed_returns_empty(self):
        from audiobooker.parser.epub import _flatten_toc

        class Exploding:
            def __iter__(self):
                raise RuntimeError("malformed TOC")

        # _walk raises -> defensive except returns [] (lines 633-635).
        assert _flatten_toc(Exploding()) == []


class TestMatchDocNameSuffix:
    def test_suffix_ambiguous(self):
        from audiobooker.parser.epub import _match_doc_name, _AmbiguousHref

        # target matches more than one by suffix -> _AMBIGUOUS_HREF (702).
        docs = {"x/sub/ch.xhtml": object(), "y/sub/ch.xhtml": object()}
        result = _match_doc_name("sub/ch.xhtml", docs)
        assert isinstance(result, _AmbiguousHref)

    def test_suffix_single_match(self):
        from audiobooker.parser.epub import _match_doc_name

        docs = {"OEBPS/inner/ch.xhtml": object()}
        assert _match_doc_name("inner/ch.xhtml", docs) == "OEBPS/inner/ch.xhtml"


# ---------------------------------------------------------------------------
# epub.py — parse_epub error paths (BadZipFile / KeyError)
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestParseEpubErrors:
    def test_bad_zip_raises_value_error(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        # Not a zip at all -> read_epub raises BadZipFile -> ValueError (1210).
        p = tmp_path / "corrupt.epub"
        p.write_bytes(b"this is definitely not a zip archive")
        with pytest.raises(ValueError, match="(?i)corrupt|valid epub"):
            parse_epub(p)


# ---------------------------------------------------------------------------
# epub.py — TOC slicing edges (anchor missing mid-doc, short prefix recovered)
# ---------------------------------------------------------------------------


@requires_ebooklib
def _write_book(tmp_path, build, name="book.epub"):
    from ebooklib import epub

    book = build(epub)
    path = tmp_path / name
    epub.write_epub(str(path), book)
    return path


@requires_ebooklib
class TestTocAnchorEdges:
    def test_missing_mid_anchor_falls_back_to_spine(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        book = epub.EpubBook()
        book.set_identifier("missing-anchor")
        book.set_title("Missing Anchor")
        book.set_language("en")
        doc = epub.EpubHtml(title="All", file_name="all.xhtml", lang="en")
        # Only c1 exists; TOC also references a non-existent #c2 anchor so the
        # second same-doc entry's anchor is missing mid-document (790-793).
        doc.content = (
            "<html><body>"
            f"<h2 id='c1'>Section One</h2><p>{words}</p>"
            f"<p>{words}</p>"
            "</body></html>"
        )
        book.add_item(doc)
        book.toc = [
            epub.Link("all.xhtml#c1", "Section One", "c1"),
            epub.Link("all.xhtml#c2", "Section Two", "c2"),
        ]
        book.spine = ["nav", doc]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        path = tmp_path / "ma.epub"
        epub.write_epub(str(path), book)

        # Falls back to spine -> one document chapter, no crash.
        _, chapters = parse_epub(path, use_toc="on")
        assert len(chapters) >= 1

    def test_short_prefix_folded_into_first_section(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        book = epub.EpubBook()
        book.set_identifier("prefix")
        book.set_title("Prefix Book")
        book.set_language("en")
        doc = epub.EpubHtml(title="All", file_name="all.xhtml", lang="en")
        # A tiny preamble sits before the first TOC anchor; too short to stand
        # alone -> positions[0] reset to 0 (line 853) and folded into section 1.
        doc.content = (
            "<html><body>"
            "<p>tiny preamble.</p>"
            f"<h2 id='c1'>Section One</h2><p>{words}</p>"
            f"<h2 id='c2'>Section Two</h2><p>{words}</p>"
            "</body></html>"
        )
        book.add_item(doc)
        book.toc = [
            epub.Link("all.xhtml#c1", "Section One", "c1"),
            epub.Link("all.xhtml#c2", "Section Two", "c2"),
        ]
        book.spine = ["nav", doc]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        path = tmp_path / "pf.epub"
        epub.write_epub(str(path), book)

        _, chapters = parse_epub(
            path, use_toc="on", min_chapter_words=50,
            keep_titled_short_chapters=False,
        )
        joined = " ".join(c.raw_text for c in chapters)
        assert "tiny preamble" in joined


# ---------------------------------------------------------------------------
# epub.py — spine helpers / reconcile edges
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestSpineAndReconcile:
    def test_non_linear_spine_doc_left_out(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        c1 = epub.EpubHtml(title="One", file_name="c1.xhtml", lang="en")
        c1.content = f"<html><body><h1>One</h1><p>{words}</p></body></html>"
        c2 = epub.EpubHtml(title="Two", file_name="c2.xhtml", lang="en")
        c2.content = f"<html><body><h1>Two</h1><p>{words}</p></body></html>"
        extra = epub.EpubHtml(title="Notes", file_name="notes.xhtml", lang="en")
        extra.content = f"<html><body><h1>Notes</h1><p>{words}</p></body></html>"

        book = epub.EpubBook()
        book.set_identifier("nonlinear")
        book.set_title("NonLinear")
        book.set_language("en")
        for it in (c1, c2, extra):
            book.add_item(it)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        # extra marked linear='no' in the spine -> left out (1358-1362 / 1070).
        book.spine = ["nav", c1, c2, (extra.id, "no")]
        path = tmp_path / "nl.epub"
        epub.write_epub(str(path), book)

        _, chapters = parse_epub(path, use_toc="off")
        titles = [c.title for c in chapters]
        assert "Notes" not in titles
        assert "One" in titles and "Two" in titles

    def test_spine_document_names_handles_bad_id(self):
        from audiobooker.parser.epub import _spine_document_names

        class FakeBook:
            spine = [("ghost-id", "yes")]

            def get_item_with_id(self, item_id):
                raise RuntimeError("no such id")

            def get_items_of_type(self, _t):
                return []

        # get_item_with_id raises -> item None -> skipped (931-936); no spine
        # entries and no manifest docs -> empty list.
        assert _spine_document_names(FakeBook()) == []


# ---------------------------------------------------------------------------
# epub.py — cover-image fallback (named "cover" image, no ITEM_COVER)
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestCoverFallback:
    def test_named_cover_image_fallback(self, tmp_path):
        import ebooklib
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        c1 = epub.EpubHtml(title="One", file_name="c1.xhtml", lang="en")
        c1.content = f"<html><body><h1>One</h1><p>{words}</p></body></html>"
        c2 = epub.EpubHtml(title="Two", file_name="c2.xhtml", lang="en")
        c2.content = f"<html><body><h1>Two</h1><p>{words}</p></body></html>"

        book = epub.EpubBook()
        book.set_identifier("cover-fallback")
        book.set_title("Cover Fallback")
        book.set_language("en")
        # An IMAGE item whose name contains "cover" but is NOT an ITEM_COVER,
        # so the fallback loop at 1273-1278 picks it.
        img = epub.EpubItem(
            uid="imgcover",
            file_name="images/cover_front.png",
            media_type="image/png",
            content=b"\x89PNG\r\n\x1a\n" + b"\x00" * 32,
        )
        img.type = ebooklib.ITEM_IMAGE
        book.add_item(img)
        book.add_item(c1)
        book.add_item(c2)
        book.toc = [c1, c2]
        book.spine = ["nav", c1, c2]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        path = tmp_path / "cf.epub"
        epub.write_epub(str(path), book)

        metadata, _ = parse_epub(path)
        assert "cover_art_path" in metadata
        assert Path(metadata["cover_art_path"]).exists()

    def test_first_image_fallback_when_no_cover_named(self, tmp_path):
        import ebooklib
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        c1 = epub.EpubHtml(title="One", file_name="c1.xhtml", lang="en")
        c1.content = f"<html><body><h1>One</h1><p>{words}</p></body></html>"
        c2 = epub.EpubHtml(title="Two", file_name="c2.xhtml", lang="en")
        c2.content = f"<html><body><h1>Two</h1><p>{words}</p></body></html>"

        book = epub.EpubBook()
        book.set_identifier("first-image")
        book.set_title("First Image")
        book.set_language("en")
        img = epub.EpubItem(
            uid="plain",
            file_name="images/figure1.jpg",
            media_type="image/jpeg",
            content=b"\xff\xd8\xff" + b"\x00" * 32,
        )
        img.type = ebooklib.ITEM_IMAGE
        book.add_item(img)
        book.add_item(c1)
        book.add_item(c2)
        book.toc = [c1, c2]
        book.spine = ["nav", c1, c2]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        path = tmp_path / "fi.epub"
        epub.write_epub(str(path), book)

        metadata, _ = parse_epub(path)
        # First image used as fallback (1280-1282).
        assert metadata.get("cover_art_path", "").endswith(".jpg")


# ===========================================================================
# text.py — scan sampling, bare numerals, clustered losers, folder reading
# ===========================================================================


class TestSampledLines:
    def test_large_file_is_sampled(self):
        from audiobooker.parser.text import _sampled_lines, _MAX_SCAN_LINES

        total = _MAX_SCAN_LINES * 4  # large enough that stride > 1
        lines = [f"line {i}" for i in range(total)]
        sampled = _sampled_lines(lines)
        # Over the cap the head/tail/stride sampler runs (109-115): it covers
        # both ends and skips interior lines rather than scanning all of them.
        assert len(sampled) < total
        assert sampled[0][0] == 0
        assert sampled[-1][0] == total - 1


class TestBareNumeralGuards:
    def test_non_consecutive_run_rejected(self):
        from audiobooker.parser.text import detect_chapter_pattern

        big = ("body " * 500).strip()
        # Sections numbered I, III (skips II) -> not a consecutive run (164-170).
        text = f"I\n\n{big}\n\nIII\n\n{big}"
        assert detect_chapter_pattern(text) is None

    def test_clustered_numeral_low_spread_rejected(self):
        from audiobooker.parser.text import detect_chapter_pattern

        # Numerals all bunched at the top, long body after -> spread < 0.25
        # so bare-numeral candidate drops them (lines 173-175).
        body = ("body " * 2000).strip()
        text = f"1\n\nshort\n\n2\n\nshort\n\n3\n\n{body}"
        assert detect_chapter_pattern(text) is None

    def test_bare_numeral_value_none_skipped(self):
        from audiobooker.parser.text import _bare_numeral_candidate

        # A short line within length cap but not a real numeral exercises the
        # pre-filter paths; two valid consecutive Romans with wide gaps win.
        big = ["body"] * 500
        lines = ["I", ""] + big + ["", "II", ""] + big
        out = _bare_numeral_candidate(lines, len(lines))
        assert out is not None


class TestClusteredChapterPattern:
    def test_clustered_contents_list_warns(self, caplog):
        import logging
        from audiobooker.parser.text import detect_chapter_pattern

        # All "Chapter N" matches clustered at the very top (a contents list),
        # followed by a long multi-line body so the matches span < 25% of the
        # document and the clustered-contents warning fires (273-284).
        toc = "\n".join(f"Chapter {i}" for i in range(1, 8))
        body = "\n".join(f"prose line number {i}" for i in range(200))
        text = f"{toc}\n{body}"
        with caplog.at_level(logging.WARNING, logger="audiobooker.parser"):
            pattern = detect_chapter_pattern(text)
        assert pattern is not None
        assert any(
            "table of contents" in r.getMessage().lower() for r in caplog.records
        )


class TestGutenbergStartOnly:
    def test_start_marker_only_trims_header(self):
        from audiobooker.parser.text import strip_gutenberg_boilerplate

        body = " ".join(["word"] * 300)
        # START present, no END -> start>0, end==len; trims header only.
        text = (
            "legal header text here\n"
            "*** START OF THE PROJECT GUTENBERG EBOOK THING ***\n"
            f"{body}"
        )
        out = strip_gutenberg_boilerplate(text)
        assert "legal header" not in out
        assert "word" in out

    def test_marker_present_but_no_regex_match_unchanged(self):
        from audiobooker.parser.text import strip_gutenberg_boilerplate

        # The casefold needle appears but neither START/END regex matches, so
        # start==0 and end==len -> returned unchanged (line 456-457).
        text = "A mention of project gutenberg in passing, nothing more here."
        assert strip_gutenberg_boilerplate(text) == text


class TestDelimiterNoMatchWarns:
    def test_explicit_delimiter_no_match_warns(self, caplog):
        import logging
        from audiobooker.parser.text import split_into_chapters

        with caplog.at_level(logging.WARNING, logger="audiobooker.parser"):
            chapters = split_into_chapters(
                "body with several words here", delimiter_pattern=r"^NEVERMATCH$"
            )
        assert len(chapters) == 1
        assert any("matched no lines" in r.getMessage() for r in caplog.records)


class TestTitleFromStem:
    def test_pure_number_non_prefix_stem(self):
        from audiobooker.parser.text import _title_from_stem

        # Pure-number stem with no title remainder -> "Chapter N" (790-791).
        assert _title_from_stem("01") == "Chapter 1"

    def test_stem_that_cleans_to_empty_returns_stem(self):
        from audiobooker.parser.text import _title_from_stem

        # Stem made only of separators -> cleaned becomes empty -> stem (795-796).
        assert _title_from_stem("___") == "___"


class TestFolderReadingEdges:
    def test_delimiter_flag_warns(self, tmp_path, caplog):
        import logging
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_text("real content here", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="audiobooker.parser"):
            read_folder_chapters(tmp_path, chapter_delimiter=r"^X$")
        assert any(
            "does not split" in r.getMessage() for r in caplog.records
        )

    def test_empty_pattern_defaults_to_txt_md(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_text("content", encoding="utf-8")
        # Pattern of only separators -> globs empty -> defaults (854-855).
        chapters = read_folder_chapters(tmp_path, pattern=";  ;")
        assert len(chapters) == 1

    def test_dotfiles_and_subdirs_skipped(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_text("keep me", encoding="utf-8")
        hidden = tmp_path / ".hidden"
        hidden.mkdir()
        (hidden / "x.txt").write_text("skip me", encoding="utf-8")
        chapters = read_folder_chapters(tmp_path)
        joined = " ".join(b for _, b in chapters)
        assert "keep me" in joined and "skip me" not in joined

    def test_utf16_bom_file_in_folder(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_bytes("héllo world".encode("utf-16"))
        chapters = read_folder_chapters(tmp_path)
        assert "héllo world" in chapters[0][1]

    def test_utf8_sig_bom_file_in_folder(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_bytes("﻿bom body".encode("utf-8"))
        chapters = read_folder_chapters(tmp_path)
        assert "bom body" in chapters[0][1]


# ===========================================================================
# text_cleaners.py — override boundaries, lexicon CSV/JSON edges
# ===========================================================================


class TestOverridePatternBoundaries:
    def test_cjk_key_no_boundary_substring(self):
        from audiobooker.parser.text_cleaners import _override_pattern

        # A CJK key gets no \b (273-278): plain escaped substring.
        pat = _override_pattern("東京")
        assert "\\b" not in pat

    def test_ascii_key_gets_boundaries(self):
        from audiobooker.parser.text_cleaners import _override_pattern

        pat = _override_pattern("Tokyo")
        assert pat.startswith("\\b") and pat.endswith("\\b")

    def test_empty_override_key_skipped(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        # Empty key hits the `if not word: continue` branch (350-351).
        out = apply_pronunciation_overrides("hello", {"": "X", "hello": "HI"})
        assert out == "HI"

    def test_punctuation_only_key_no_boundary(self):
        from audiobooker.parser.text_cleaners import _override_pattern

        # Leading/trailing char is punctuation -> _needs_boundary False (276-277).
        pat = _override_pattern("(x)")
        assert not pat.startswith("\\b") and not pat.endswith("\\b")


class TestLexiconEdges:
    def test_csv_blank_rows_and_short_rows_skipped(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "lex.csv"
        # Blank row, a one-cell short row, then a valid row (517 / 524).
        p.write_text("\n\nonlyone\nfoo,faux\n", encoding="utf-8")
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"
        assert "onlyone" not in loaded

    def test_csv_empty_word_skipped(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "lex2.csv"
        p.write_text(",replacement\nfoo,faux\n", encoding="utf-8")
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"
        assert "" not in loaded

    def test_json_list_non_dict_and_no_word_skipped(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "list.json"
        # non-dict entry (499) and a dict with no word (502) are both skipped.
        p.write_text(
            '["not-a-dict", {"replacement": "x"}, '
            '{"word": "foo", "replacement": "faux"}]',
            encoding="utf-8",
        )
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"
        assert len(loaded) == 1

    def test_csv_non_utf8_raises(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "latin.csv"
        # 0xff is invalid UTF-8 -> UnicodeDecodeError -> ValueError (474-478).
        p.write_bytes(b"foo,fa\xffux\n")
        with pytest.raises(ValueError, match="(?i)utf-8"):
            load_lexicon(p)


# ===========================================================================
# dialogue.py — raya / split-quote / tag-opener edges
# ===========================================================================

RAYA = "—"


def _compile(text, lang="en", casting=None):
    from audiobooker.casting.dialogue import compile_chapter
    from audiobooker.language.profile import get_profile
    from audiobooker.models import CastingTable, Chapter

    casting = casting if casting is not None else CastingTable()
    chapter = Chapter(index=0, title="Ch", raw_text=text)
    chapter.utterances = compile_chapter(chapter, casting, profile=get_profile(lang))
    return chapter


def _dia(chapter):
    return [u for u in chapter.utterances if u.utterance_type.value == "dialogue"]


class TestRayaHelpers:
    def test_dash_markers_from_explicit_profile(self):
        from audiobooker.casting.dialogue import _dash_dialogue_markers
        from audiobooker.language.profile import LanguageProfile

        prof = LanguageProfile(
            code="zz",
            name="Z",
            dash_dialogue_markers=("¡",),
        )
        # Explicit markers win (lines 62-64).
        assert _dash_dialogue_markers(prof) == ("¡",)

    def test_dash_markers_empty_for_english(self):
        from audiobooker.casting.dialogue import _dash_dialogue_markers
        from audiobooker.language.profile import get_profile

        assert _dash_dialogue_markers(get_profile("en")) == ()

    def test_tag_opener_re_none_without_verbs(self):
        from audiobooker.casting.dialogue import _tag_opener_re

        assert _tag_opener_re("zz", frozenset()) is None

    def test_speech_verb_re_none_without_verbs(self):
        from audiobooker.casting.dialogue import _speech_verb_re

        assert _speech_verb_re("zz", frozenset()) is None


class TestRayaResumption:
    def test_interposed_tag_resumes_same_speaker(self):
        # "—Sí —respondió él—. Vamos ahora mismo." is one speaker across the
        # closing raya of the tag (FEAT-CAST-004, lines around 160-180).
        text = f"{RAYA}Sí {RAYA}respondió él{RAYA}. Vamos ahora mismo.\n"
        dia = _dia(_compile(text, "es"))
        joined = " ".join(u.text for u in dia)
        assert "Sí" in joined
        assert "Vamos ahora mismo" in joined

    def test_mid_line_raya_punctuation_not_opener(self):
        # A mid-line raya that is punctuation (followed by a comma) does not
        # open speech (FEAT-CAST-006 guard, lines 277/280/298).
        text = (
            f"{RAYA}Vamos {RAYA}insistió Marta, y salió por la puerta trasera.\n"
        )
        chapter = _compile(text, "es")
        dia = _dia(chapter)
        joined = " ".join(u.text for u in dia)
        assert "Vamos" in joined
        assert "insistió Marta" not in joined


class TestSplitQuoteGap:
    def test_split_quote_english_front_back_same_speaker(self):
        # "Kessler," Petrov said carefully, "is on the manifest." -> both halves
        # attributed to Petrov via split-quote continuation (421, 461-469).
        text = '"Kessler," Petrov said carefully, "is on the manifest."\n'
        dia = _dia(_compile(text))
        assert len(dia) == 2
        assert dia[0].speaker == "Petrov"
        assert dia[1].speaker == "Petrov"

    def test_front_sentence_final_not_a_split(self):
        from audiobooker.casting.dialogue import _is_split_quote_gap
        from audiobooker.language.profile import get_profile

        # Front half ends a sentence -> not a split quote (line 786-787).
        assert _is_split_quote_gap(
            "Was it?", " she said, ", get_profile("en"),
        ) is False

    def test_tag_without_resume_punct_not_a_split(self):
        from audiobooker.casting.dialogue import _is_split_quote_gap
        from audiobooker.language.profile import get_profile

        # Tag does not end in comma/dash -> not a split quote (788-789).
        assert _is_split_quote_gap(
            "Kessler", " she said then ", get_profile("en"),
        ) is False

    def test_gap_too_long_not_a_split(self):
        from audiobooker.casting.dialogue import _is_split_quote_gap
        from audiobooker.language.profile import get_profile

        long_gap = ", " + ("word " * 60) + "said, "
        assert _is_split_quote_gap(
            "Kessler", long_gap, get_profile("en"),
        ) is False


class TestUtterancesToScriptParams:
    def test_voice_param_hints_emitted(self):
        from audiobooker.casting.dialogue import utterances_to_script
        from audiobooker.models import CastingTable, Utterance, UtteranceType

        casting = CastingTable()
        char = casting.cast("Alice", "af_heart")
        char.speed = 1.3
        char.pitch_shift = 2.0
        char.emphasis = 1.5
        utt = Utterance(
            speaker="Alice",
            text="Hi.",
            utterance_type=UtteranceType.DIALOGUE,
        )
        script = utterances_to_script([utt], casting)
        # speed/pitch/emphasis hints (lines 2021-2026).
        assert "speed:1.3" in script
        assert "pitch:2.0" in script
        assert "emphasis:1.5" in script

    def test_pause_and_direction_lines(self):
        from audiobooker.casting.dialogue import utterances_to_script
        from audiobooker.models import Utterance, UtteranceType

        pause = Utterance(
            speaker="narrator", text="pause:500ms",
            utterance_type=UtteranceType.PAUSE,
        )
        sfx = Utterance(
            speaker="narrator", text="door slam",
            utterance_type=UtteranceType.DIRECTION,
        )
        script = utterances_to_script([pause, sfx])
        assert "[PAUSE] pause:500ms" in script
        assert "[SFX] door slam" in script


class TestCompileEmptyChapter:
    def test_blank_raw_text_returns_empty(self):
        from audiobooker.casting.dialogue import compile_chapter
        from audiobooker.models import CastingTable, Chapter

        chapter = Chapter(index=0, title="C", raw_text="   ")
        assert compile_chapter(chapter, CastingTable()) == []


class TestIsValidSpeakerName:
    def test_empty_name_invalid(self):
        from audiobooker.casting.dialogue import is_valid_speaker_name
        from audiobooker.models import CastingTable

        # Empty name -> False (line 277).
        assert is_valid_speaker_name("", CastingTable()) is False

    def test_blacklisted_name_invalid(self):
        from audiobooker.casting.dialogue import is_valid_speaker_name
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        profile = get_profile("en")
        blacklisted = next(iter(profile.speaker_blacklist))
        # A blacklisted token is rejected (line 293-298 region).
        assert is_valid_speaker_name(
            blacklisted, CastingTable(), profile=profile,
        ) is False


# ===========================================================================
# speaker_resolver.py — alias/merge/coref edges
# ===========================================================================


def _mk_result(quotes=None, entities=None, success=True):
    from audiobooker.nlp.booknlp_adapter import BookNLPResult

    return BookNLPResult(
        quotes=quotes or [],
        entities=entities or [],
        speakers=[],
        success=success,
    )


class _FakeAdapter:
    def __init__(self, result, available=True):
        self._result = result
        self._available = available

    def is_available(self):
        return self._available

    def analyze(self, text):
        return self._result


class TestStripTitleNoTitles:
    def test_profile_without_titles_returns_name(self):
        from audiobooker.nlp.speaker_resolver import _strip_title
        from audiobooker.language.profile import LanguageProfile

        prof = LanguageProfile(code="zz", name="Z", name_titles=())
        # No titles configured -> name returned stripped (lines 476-477).
        assert _strip_title("  Merrin  ", prof) == "Merrin"


class TestNameOverlapMergeEdges:
    def test_shared_surname_single_title_merges(self):
        from audiobooker.nlp.speaker_resolver import _name_overlap_merges
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        casting = CastingTable()
        a = casting.cast("Captain Holmes", "v1")
        b = casting.cast("Holmes", "v2")
        a.line_count = 1
        b.line_count = 4
        merges = _name_overlap_merges(casting, get_profile("en"))
        # Shared surname "Holmes", only one titled -> merge proposed (523-540).
        assert merges
        assert merges[0].speaker == "Holmes"
        assert merges[0].candidate == "Captain Holmes"

    def test_narrator_slot_skipped(self):
        from audiobooker.nlp.speaker_resolver import _name_overlap_merges
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        casting = CastingTable()
        casting.cast("narrator", "v0")
        casting.cast("Solo", "v1")
        # Only narrator + one real slot -> nothing to merge (509 skip narrator).
        assert _name_overlap_merges(casting, get_profile("en")) == []

    def test_identical_name_not_self_merged(self):
        from audiobooker.nlp.speaker_resolver import _name_overlap_merges
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        casting = CastingTable()
        casting.cast("Watson", "v1")
        # A single distinct slot never pairs with itself (534-538 region).
        assert _name_overlap_merges(casting, get_profile("en")) == []


class TestCollectAliasReferringExpression:
    def test_confirmed_the_x_slot_kept_as_referring(self):
        from audiobooker.nlp.speaker_resolver import _collect_alias_candidates
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        casting = CastingTable()
        # "The Doctor" is a confirmed slot but a referring expression, so the
        # guard keeps it and uses the cast-slot name (461-469).
        casting.cast("The Doctor", "v1")
        text = "Across the room the Doctor waited patiently by the door."
        cands = _collect_alias_candidates(text, casting, get_profile("en"))
        assert any(c == "The Doctor" for c in cands)

    def test_existing_alias_skipped(self):
        from audiobooker.nlp.speaker_resolver import _collect_alias_candidates
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable

        casting = CastingTable()
        char = casting.cast("Holmes", "v1")
        char.aliases.append("Dr. Holmes")
        text = "Dr. Holmes entered the drawing room."
        cands = _collect_alias_candidates(text, casting, get_profile("en"))
        # Already an alias -> skipped (line 461).
        assert "Dr. Holmes" not in cands


class TestResolverMatchEdges:
    def test_normalize_for_match_quotes(self):
        from audiobooker.nlp.speaker_resolver import SpeakerResolver

        n = SpeakerResolver._normalize_for_match
        assert n("‘Hi’ — there") == "hi there"

    def test_build_map_conflicting_second_speaker(self):
        from audiobooker.nlp.booknlp_adapter import QuoteAttribution
        from audiobooker.nlp.speaker_resolver import SpeakerResolver

        r = SpeakerResolver(mode="off")
        result = _mk_result([
            QuoteAttribution(
                quote_text="Yes.", speaker="Al", start=0, end=0, confidence=0.9
            ),
            QuoteAttribution(
                quote_text="Yes!", speaker="Bo", start=0, end=0, confidence=0.9
            ),
        ])
        m = r._build_attribution_map(result)
        assert m.get("yes") == ("", 0.0)

    def test_match_poisoned_key_returns_none(self):
        from audiobooker.nlp.speaker_resolver import SpeakerResolver
        from audiobooker.models import Utterance

        r = SpeakerResolver(mode="off")
        utt = Utterance(speaker="unknown", text="Yes.", line_index=0)
        # A poisoned ("", 0.0) exact entry -> no speaker -> None (line 347-348).
        assert r._match_utterance(utt, {"yes": ("", 0.0)}) is None


# ===========================================================================
# Additional top-up for remaining mission-listed branches
# ===========================================================================


class TestRayaResumptionDirect:
    def _re(self):
        import re as _r

        return _r.compile("—")

    def test_no_closing_raya_returns_none(self):
        import re as _r
        from audiobooker.casting.dialogue import _raya_resumption

        marker = self._re()
        body = "—dijo Petrov con cuidado y se fue"
        inner = _r.compile("—").search(body)
        # No second (closing) raya -> None.
        assert _raya_resumption(body, inner, marker) is None

    def test_resumption_after_closing_raya(self):
        import re as _r
        from audiobooker.casting.dialogue import _raya_resumption

        marker = self._re()
        # "Sí —dijo él—. Vamos." — the closing raya hands back; resume = ". Vamos"
        body = "Sí —dijo él—. Vamos ahora."
        inner = _r.compile("—").search(body)
        result = _raya_resumption(body, inner, marker)
        assert result is not None
        _off, text = result
        assert "Vamos ahora" in text

    def test_tag_ends_with_sentence_punct_returns_none(self):
        import re as _r
        from audiobooker.casting.dialogue import _raya_resumption

        marker = self._re()
        # Sentence-final punctuation directly before the next raya -> None.
        body = "Vete —dijo ella. —No quiero"
        inner = _r.compile("—").search(body)
        assert _raya_resumption(body, inner, marker) is None


class TestDetectDialogueDirect:
    def test_paragraph_spanning_quote_detected(self):
        from audiobooker.casting.dialogue import detect_dialogue

        # Open quote with its close on the NEXT line -> continued dialogue
        # branch (lines 461-469).
        text = '"This begins here\nand ends on the next line."'
        segs = detect_dialogue(text)
        assert any(is_dia and "ends on the next" in c for c, is_dia, _, _ in segs)

    def test_em_dash_interrupted_detected(self):
        from audiobooker.casting.dialogue import detect_dialogue

        # Em-dash before the closing quote with no standard pairing (484-485).
        text = 'Then it happened: "I was going to—"'
        segs = detect_dialogue(text)
        assert any(is_dia for _c, is_dia, _s, _e in segs)

    def test_empty_text_returns_empty(self):
        from audiobooker.casting.dialogue import detect_dialogue

        assert detect_dialogue("   ") == []


class TestInlineOverrideEmotionFallback:
    def test_inline_override_takes_chapter_mood(self):
        from audiobooker.casting.dialogue import compile_chapter
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable, Chapter

        chapter = Chapter(
            index=0, title="C",
            raw_text='[Alice] "Hello there everyone."',
        )
        chapter.mood = "somber"
        utts = compile_chapter(chapter, CastingTable(), profile=get_profile("en"))
        dia = [u for u in utts if u.utterance_type.value == "dialogue"]
        assert dia
        # Inline [Alice] override with no emotion inherits chapter mood (1514-1515).
        assert dia[0].speaker == "Alice"
        assert dia[0].emotion == "somber"

    def test_inline_override_takes_scene_emotion(self):
        from audiobooker.casting.dialogue import compile_chapter
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable, Chapter

        chapter = Chapter(
            index=0, title="C",
            raw_text='[scene:tense]\n\n[Bob] "We have to move now."\n\n[/scene]',
        )
        utts = compile_chapter(chapter, CastingTable(), profile=get_profile("en"))
        dia = [u for u in utts if u.utterance_type.value == "dialogue"]
        assert dia
        # Inline override with active scene emotion -> scene fills it (1512-1513).
        assert dia[0].speaker == "Bob"
        assert dia[0].emotion == "tense"


class TestCompileParagraphEdges:
    def test_blank_middle_paragraph_skipped(self):
        from audiobooker.casting.dialogue import compile_chapter
        from audiobooker.language.profile import get_profile
        from audiobooker.models import CastingTable, Chapter

        # A paragraph of only whitespace between two real ones -> continue (1330).
        chapter = Chapter(
            index=0, title="C",
            raw_text="First real paragraph here.\n\n   \n\nSecond real paragraph.",
        )
        utts = compile_chapter(chapter, CastingTable(), profile=get_profile("en"))
        assert len(utts) == 2


class TestBareNumeralLowSpread:
    def test_numerals_clustered_low_spread(self):
        from audiobooker.parser.text import _bare_numeral_candidate

        # Two consecutive numerals bunched at the very top, then a long body of
        # many lines -> spread < 0.25 -> rejected (line 173-175).
        lines = ["1", "", "2"] + ["body line"] * 400
        assert _bare_numeral_candidate(lines, len(lines)) is None


class TestExtractorCloseSpanNoStart:
    def test_close_footnote_span_without_start(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        ex = HTMLTextExtractor()
        # No span was opened -> _span_start_index is None -> early return (208).
        ex._close_footnote_span()  # must not raise
        assert ex._span_start_index is None

    def test_emit_cell_separator_no_parts(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        ex = HTMLTextExtractor()
        # No prior parts -> early return (line 223-224).
        ex._emit_cell_separator()
        assert ex._parts == []

    def test_emit_cell_separator_after_trailing_space(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        ex = HTMLTextExtractor()
        ex._parts = ["word "]
        ex._emit_cell_separator()
        # Trailing-space branch rewrites the last part with ", " (229-230).
        assert ex._parts[-1].endswith(", ")

    def test_emit_cell_separator_already_comma(self):
        from audiobooker.parser.epub import HTMLTextExtractor

        ex = HTMLTextExtractor()
        ex._parts = ["word, "]
        ex._emit_cell_separator()
        # Already ends with ", " -> left alone (line 226-227).
        assert ex._parts == ["word, "]
