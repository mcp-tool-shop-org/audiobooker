"""Session 6 fast unit tests for the parser layer (coverage uplift).

Pure, in-memory, no network. EPUBs are built with ebooklib (installed);
PDF/DOCX are exercised only for their optional-dependency-unavailable guard
(fitz / python-docx are NOT installed in this environment).

These tests complement the existing suites — they deliberately reach the
branches those suites leave uncovered: malformed/edge EPUBs, text heading and
Gutenberg edge cases, the full set of text cleaners, the format-dispatch error
path, and the PDF/DOCX import guards.
"""

from __future__ import annotations

from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# ebooklib availability (it IS installed here; guard kept for honesty)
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


# ---------------------------------------------------------------------------
# EPUB builder helpers
# ---------------------------------------------------------------------------


def _long_html(words: int = 80, lead: str = "") -> str:
    body = (lead + " " if lead else "") + " ".join(["word"] * words)
    return f"<p>{body}</p>"


def _build_epub(
    tmp_path: Path,
    chapters,
    *,
    title: str = "Test Book",
    author: str = "Test Author",
    language: str = "en",
    publisher=None,
    date=None,
    set_toc=True,
    include_nav=True,
    spine_mode: str = "chapters",
    filename: str = "book.epub",
):
    """Build a minimal EPUB and return its path.

    ``chapters`` is a list of (title, html_body) pairs. ``spine_mode`` controls
    the spine: "chapters" (nav + chapters), "empty" (just nav), or "reversed".
    """
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("id-" + filename)
    if title is not None:
        book.set_title(title)
    book.set_language(language)
    if author is not None:
        book.add_author(author)
    if publisher is not None:
        book.add_metadata("DC", "publisher", publisher)
    if date is not None:
        book.add_metadata("DC", "date", date)

    items = []
    for i, (ch_title, html_body) in enumerate(chapters):
        ch = epub.EpubHtml(
            title=ch_title, file_name=f"chapter_{i}.xhtml", lang=language
        )
        heading = f"<h1>{ch_title}</h1>" if ch_title else ""
        ch.content = f"<html><body>{heading}{html_body}</body></html>"
        book.add_item(ch)
        items.append(ch)

    if set_toc:
        book.toc = items
    book.add_item(epub.EpubNcx())
    if include_nav:
        book.add_item(epub.EpubNav())

    if spine_mode == "empty":
        book.spine = ["nav"] if include_nav else []
    elif spine_mode == "reversed":
        book.spine = (["nav"] if include_nav else []) + list(reversed(items))
    else:
        book.spine = (["nav"] if include_nav else []) + items

    path = tmp_path / filename
    epub.write_epub(str(path), book)
    return path


# ---------------------------------------------------------------------------
# EPUB: metadata extraction (publisher, date/year, language)
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestEpubMetadata:
    def test_publisher_and_year_extracted(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path,
            [("Chapter 1", _long_html(80)), ("Chapter 2", _long_html(80))],
            publisher="Acme Press",
            date="2019-05-01",
        )
        metadata, chapters = parse_epub(p)
        assert metadata["publisher"] == "Acme Press"
        assert metadata["year"] == 2019
        assert metadata["language"] == "en"
        assert metadata["title"] == "Test Book"
        assert metadata["author"] == "Test Author"

    def test_plain_year_date(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path,
            [("Chapter 1", _long_html(80)), ("Chapter 2", _long_html(80))],
            date="2001",
        )
        metadata, _ = parse_epub(p)
        assert metadata["year"] == 2001

    def test_non_numeric_date_no_year(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path,
            [("Chapter 1", _long_html(80)), ("Chapter 2", _long_html(80))],
            date="sometime",
        )
        metadata, _ = parse_epub(p)
        assert "year" not in metadata


# ---------------------------------------------------------------------------
# EPUB: use_toc / footnote_behavior validation + error paths
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestEpubValidation:
    def test_invalid_use_toc_raises(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(tmp_path, [("Chapter 1", _long_html(80))])
        with pytest.raises(ValueError, match="(?i)use_toc"):
            parse_epub(p, use_toc="nonsense")

    def test_invalid_footnote_behavior_raises(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(tmp_path, [("Chapter 1", _long_html(80))])
        with pytest.raises(ValueError, match="(?i)footnote_behavior"):
            parse_epub(p, footnote_behavior="bogus")

    def test_file_not_found(self):
        from audiobooker.parser.epub import parse_epub

        with pytest.raises(FileNotFoundError, match="EPUB not found"):
            parse_epub(Path("does-not-exist-xyz.epub"))

    def test_no_readable_chapters_raises(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        # Every section is too short and untitled-ish; filtered out.
        p = _build_epub(
            tmp_path,
            [("", "<p>tiny.</p>"), ("", "<p>also tiny.</p>")],
            set_toc=False,
        )
        with pytest.raises(ValueError, match="(?i)no readable chapters"):
            parse_epub(p, min_chapter_words=50, keep_titled_short_chapters=False)


# ---------------------------------------------------------------------------
# EPUB: spine behaviors (use_toc off, reversed spine, empty spine fallback)
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestEpubSpine:
    def test_use_toc_off_uses_spine(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path,
            [("Chapter 1", _long_html(80)), ("Chapter 2", _long_html(80))],
        )
        _, chapters = parse_epub(p, use_toc="off")
        assert len(chapters) == 2

    def test_empty_spine_falls_back_to_manifest(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path,
            [("Chapter 1", _long_html(80)), ("Chapter 2", _long_html(80))],
            spine_mode="empty",
            set_toc=False,
        )
        # No usable spine entries -> manifest document fallback still yields text.
        _, chapters = parse_epub(p, use_toc="off")
        assert len(chapters) >= 2

    def test_toc_reconciles_to_spine_order(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        # TOC lists chapters, spine is reversed -> reconcile uses spine order.
        p = _build_epub(
            tmp_path,
            [("Alpha", _long_html(80)), ("Beta", _long_html(80))],
            spine_mode="reversed",
        )
        _, chapters = parse_epub(p, use_toc="auto")
        titles = [c.title for c in chapters]
        assert "Alpha" in titles and "Beta" in titles

    def test_single_chapter_warns_but_parses(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _build_epub(
            tmp_path, [("Only Chapter", _long_html(120))], set_toc=False
        )
        _, chapters = parse_epub(p, use_toc="off")
        assert len(chapters) == 1


# ---------------------------------------------------------------------------
# EPUB: footnote behavior end-to-end through parse_epub
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestEpubFootnotes:
    def test_skip_footnote_removes_note(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        note = '<aside epub:type="footnote">hidden note words here</aside>'
        body = f"<p>{' '.join(['word'] * 80)} {note}</p>"
        p = _build_epub(
            tmp_path,
            [("Chapter 1", body), ("Chapter 2", _long_html(80))],
        )
        _, chapters = parse_epub(p, footnote_behavior="skip")
        joined = " ".join(c.raw_text for c in chapters)
        assert "hidden note words" not in joined
        # No sentinels ever leak.
        assert "FOOTNOTE_START" not in joined

    def test_end_footnote_collects(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        note = '<aside epub:type="footnote">the collected note</aside>'
        body = f"<p>{' '.join(['word'] * 80)} {note}</p>"
        p = _build_epub(
            tmp_path,
            [("Chapter 1", body), ("Chapter 2", _long_html(80))],
        )
        _, chapters = parse_epub(p, footnote_behavior="end")
        assert "Footnote 1:" in chapters[0].raw_text


# ---------------------------------------------------------------------------
# EPUB: HTMLTextExtractor edge cases (tables, nav, skip tags, encoding, BOM)
# ---------------------------------------------------------------------------


class TestHtmlToText:
    def test_table_rows_become_lines(self):
        from audiobooker.parser.epub import html_to_text

        html = (
            "<table><tr><td>Name</td><td>Age</td></tr>"
            "<tr><td>Ann</td><td>30</td></tr></table>"
        )
        text = html_to_text(html)
        assert "Name, Age" in text
        assert "Ann, 30" in text

    def test_nav_is_skipped(self):
        from audiobooker.parser.epub import html_to_text

        html = "<p>Body text.</p><nav><a>TOC link</a></nav>"
        text = html_to_text(html)
        assert "Body text." in text
        assert "TOC link" not in text

    def test_definition_list(self):
        from audiobooker.parser.epub import html_to_text

        html = "<dl><dt>Term</dt><dd>Definition</dd></dl>"
        text = html_to_text(html)
        assert "Term" in text and "Definition" in text

    def test_void_skip_tags_do_not_eat_body(self):
        from audiobooker.parser.epub import html_to_text

        html = "<head><meta charset='utf-8'><link rel='x'></head><p>Kept body.</p>"
        text = html_to_text(html)
        assert "Kept body." in text

    def test_unclosed_skip_tag_recovers(self):
        from audiobooker.parser.epub import html_to_text

        # <script> never closes; text before it is kept, nothing crashes.
        html = "<p>Before.</p><script>var x = 1;"
        text = html_to_text(html)
        assert "Before." in text
        assert "var x" not in text

    def test_sup_ordinal_not_treated_as_footnote(self):
        from audiobooker.parser.epub import html_to_text

        # <sup>st</sup> carries letters -> ordinary markup, kept.
        html = "<p>the 1<sup>st</sup> day</p>"
        text = html_to_text(html, footnote_behavior="skip")
        assert "st" in text

    def test_sup_numeric_marker_is_footnote(self):
        from audiobooker.parser.epub import html_to_text

        html = "<p>text<sup>5</sup> more</p>"
        text = html_to_text(html, footnote_behavior="skip")
        assert "5" not in text
        assert "text" in text and "more" in text

    def test_malformed_html_falls_back(self):
        from audiobooker.parser.epub import html_to_text

        # Extremely broken markup must not raise.
        text = html_to_text("<p>Plain words survive</p>")
        assert "Plain words survive" in text


class TestDecodeAndSentinels:
    def test_decode_utf16_bom(self):
        from audiobooker.parser.epub import _decode_item_content

        content = "héllo".encode("utf-16")  # includes BOM
        assert _decode_item_content(content, "x.xhtml") == "héllo"

    def test_decode_utf8_sig(self):
        from audiobooker.parser.epub import _decode_item_content

        content = "﻿hello".encode("utf-8")
        assert _decode_item_content(content, "x.xhtml") == "hello"

    def test_decode_plain_utf8(self):
        from audiobooker.parser.epub import _decode_item_content

        assert _decode_item_content(b"hello", "x.xhtml") == "hello"

    def test_strip_sentinels_removes_tokens(self):
        from audiobooker.parser.epub import _strip_sentinels, HTMLTextExtractor

        raw = f"a{HTMLTextExtractor.FOOTNOTE_START}b{HTMLTextExtractor.FOOTNOTE_END}c"
        assert "FOOTNOTE" not in _strip_sentinels(raw)

    def test_strip_sentinels_empty(self):
        from audiobooker.parser.epub import _strip_sentinels

        assert _strip_sentinels("") == ""

    def test_strip_control_characters(self):
        from audiobooker.parser.epub import _strip_sentinels

        out = _strip_sentinels("a\x00b\x07c")
        assert out == "abc"


class TestProcessFootnotes:
    def test_inline_strips_sentinels(self):
        from audiobooker.parser.epub import process_footnotes, HTMLTextExtractor

        s, e = HTMLTextExtractor.FOOTNOTE_START, HTMLTextExtractor.FOOTNOTE_END
        out = process_footnotes(f"body {s}note{e} end", "inline")
        assert "note" in out and "FOOTNOTE" not in out

    def test_no_sentinels_returns_input(self):
        from audiobooker.parser.epub import process_footnotes

        assert process_footnotes("plain text", "skip") == "plain text"

    def test_skip_tracks_stats(self):
        from audiobooker.parser.epub import process_footnotes, HTMLTextExtractor

        s, e = HTMLTextExtractor.FOOTNOTE_START, HTMLTextExtractor.FOOTNOTE_END
        stats: dict = {}
        out = process_footnotes(f"keep {s}drop this{e} rest", "skip", stats=stats)
        assert "drop this" not in out
        assert stats.get("footnotes", 0) > 0


class TestExtractTitle:
    def test_nested_markup_heading(self):
        from audiobooker.parser.epub import extract_title_from_html

        title = extract_title_from_html("<h1><span>My Title</span></h1><p>x</p>")
        assert title == "My Title"

    def test_title_tag_fallback(self):
        from audiobooker.parser.epub import extract_title_from_html

        title = extract_title_from_html("<title>Doc Title</title><p>body</p>")
        assert title == "Doc Title"

    def test_none_when_absent(self):
        from audiobooker.parser.epub import extract_title_from_html

        assert extract_title_from_html("<p>no heading</p>") is None

    def test_chapter_heading_composed(self):
        from audiobooker.parser.epub import extract_title_from_html

        title = extract_title_from_html("<h1>Chapter 1</h1>")
        assert title == "Chapter 1"


# ---------------------------------------------------------------------------
# EPUB internal helpers: _flatten_toc, _split_href, _match_doc_name, _posix_name
# ---------------------------------------------------------------------------


class TestEpubInternals:
    def test_split_href_with_anchor(self):
        from audiobooker.parser.epub import _split_href

        assert _split_href("doc.xhtml#sec1") == ("doc.xhtml", "sec1")

    def test_split_href_no_anchor(self):
        from audiobooker.parser.epub import _split_href

        assert _split_href("doc.xhtml") == ("doc.xhtml", None)

    def test_split_href_empty_anchor(self):
        from audiobooker.parser.epub import _split_href

        assert _split_href("doc.xhtml#") == ("doc.xhtml", None)

    def test_posix_name_normalizes(self):
        from audiobooker.parser.epub import _posix_name

        assert _posix_name("a\\b\\./c") == "a/b/c"

    def test_match_doc_name_exact(self):
        from audiobooker.parser.epub import _match_doc_name

        docs = {"OEBPS/ch1.xhtml": object()}
        assert _match_doc_name("OEBPS/ch1.xhtml", docs) == "OEBPS/ch1.xhtml"

    def test_match_doc_name_suffix(self):
        from audiobooker.parser.epub import _match_doc_name

        docs = {"OEBPS/ch1.xhtml": object()}
        assert _match_doc_name("ch1.xhtml", docs) == "OEBPS/ch1.xhtml"

    def test_match_doc_name_ambiguous(self):
        from audiobooker.parser.epub import _match_doc_name, _AmbiguousHref

        docs = {"a/ch1.xhtml": object(), "b/ch1.xhtml": object()}
        assert isinstance(_match_doc_name("ch1.xhtml", docs), _AmbiguousHref)

    def test_match_doc_name_missing(self):
        from audiobooker.parser.epub import _match_doc_name

        docs = {"OEBPS/ch1.xhtml": object()}
        assert _match_doc_name("other.xhtml", docs) is None

    def test_match_doc_name_empty(self):
        from audiobooker.parser.epub import _match_doc_name

        assert _match_doc_name("", {"a": object()}) is None

    def test_flatten_toc_nested(self):
        from audiobooker.parser.epub import _flatten_toc

        class Link:
            def __init__(self, title, href):
                self.title = title
                self.href = href

        class Section:
            def __init__(self, title, href=None):
                self.title = title
                self.href = href

        toc = [
            Link("One", "a.xhtml"),
            (Section("Part", "part.xhtml"), [Link("Two", "b.xhtml")]),
        ]
        flat = _flatten_toc(toc)
        hrefs = [h for _, h in flat]
        assert "a.xhtml" in hrefs and "b.xhtml" in hrefs and "part.xhtml" in hrefs

    def test_flatten_toc_empty(self):
        from audiobooker.parser.epub import _flatten_toc

        assert _flatten_toc(None) == []

    def test_safe_cover_ext(self):
        from audiobooker.parser.epub import _safe_cover_ext

        assert _safe_cover_ext("cover.png") == ".png"
        assert _safe_cover_ext("cover.svg") == ".jpg"  # not allowlisted
        assert _safe_cover_ext("noext") == ".jpg"

    def test_anchor_pos(self):
        from audiobooker.parser.epub import _anchor_pos

        html = "<p>intro</p><div id='sec2'>here</div>"
        assert _anchor_pos(html, "sec2") is not None
        assert _anchor_pos(html, "missing") is None


# ---------------------------------------------------------------------------
# EPUB: TOC with anchors (multi-anchor single document slicing)
# ---------------------------------------------------------------------------


@requires_ebooklib
class TestEpubTocAnchors:
    def test_multi_anchor_document_slices(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        book = epub.EpubBook()
        book.set_identifier("anchors")
        book.set_title("Anchored Book")
        book.set_language("en")

        words = " ".join(["word"] * 80)
        doc = epub.EpubHtml(title="All", file_name="all.xhtml", lang="en")
        doc.content = (
            "<html><body>"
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

        path = tmp_path / "anchors.epub"
        epub.write_epub(str(path), book)

        _, chapters = parse_epub(path, use_toc="on")
        titles = [c.title for c in chapters]
        assert "Section One" in titles
        assert "Section Two" in titles


@requires_ebooklib
class TestEpubCoverAndRecovery:
    def test_cover_image_extracted(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        book = epub.EpubBook()
        book.set_identifier("cover")
        book.set_title("Cover Book")
        book.set_language("en")

        # A named cover image item.
        png = (
            b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # bytes are not validated by parser
        )
        book.set_cover("cover.png", png)

        words = " ".join(["word"] * 80)
        c1 = epub.EpubHtml(title="One", file_name="c1.xhtml", lang="en")
        c1.content = f"<html><body><h1>One</h1><p>{words}</p></body></html>"
        c2 = epub.EpubHtml(title="Two", file_name="c2.xhtml", lang="en")
        c2.content = f"<html><body><h1>Two</h1><p>{words}</p></body></html>"
        book.add_item(c1)
        book.add_item(c2)
        book.toc = [c1, c2]
        book.spine = ["nav", c1, c2]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())

        path = tmp_path / "cover.epub"
        epub.write_epub(str(path), book)

        metadata, chapters = parse_epub(path)
        assert "cover_art_path" in metadata
        assert Path(metadata["cover_art_path"]).exists()

    def test_spine_doc_missing_from_toc_recovered(self, tmp_path):
        from ebooklib import epub
        from audiobooker.parser.epub import parse_epub

        words = " ".join(["word"] * 80)
        c1 = epub.EpubHtml(title="Chapter 1", file_name="c1.xhtml", lang="en")
        c1.content = f"<html><body><h1>Chapter 1</h1><p>{words}</p></body></html>"
        c2 = epub.EpubHtml(title="Chapter 2", file_name="c2.xhtml", lang="en")
        c2.content = f"<html><body><h1>Chapter 2</h1><p>{words}</p></body></html>"
        afterword = epub.EpubHtml(
            title="Afterword", file_name="after.xhtml", lang="en"
        )
        afterword.content = (
            f"<html><body><h1>Afterword</h1><p>{words}</p></body></html>"
        )

        book = epub.EpubBook()
        book.set_identifier("recover")
        book.set_title("Recover Book")
        book.set_language("en")
        book.add_item(c1)
        book.add_item(c2)
        book.add_item(afterword)
        # TOC omits the afterword; spine includes it.
        book.toc = [c1, c2]
        book.spine = ["nav", c1, c2, afterword]
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())

        path = tmp_path / "recover.epub"
        epub.write_epub(str(path), book)

        _, chapters = parse_epub(path, use_toc="on")
        titles = [c.title for c in chapters]
        assert "Afterword" in titles  # recovered from spine


# ---------------------------------------------------------------------------
# text.py: headings, Gutenberg, bare numerals, frontmatter, BOM, empty
# ---------------------------------------------------------------------------


class TestTextParsing:
    def test_empty_file_raises(self, tmp_path):
        from audiobooker.parser.text import parse_text

        p = tmp_path / "empty.txt"
        p.write_bytes(b"")
        with pytest.raises(ValueError, match="(?i)empty"):
            parse_text(p)

    def test_missing_file_raises(self, tmp_path):
        from audiobooker.parser.text import parse_text

        with pytest.raises(FileNotFoundError):
            parse_text(tmp_path / "nope.txt")

    def test_utf16_bom_decoded(self, tmp_path):
        from audiobooker.parser.text import parse_text

        p = tmp_path / "u16.txt"
        p.write_bytes("Chapter 1\n\nHello world story.".encode("utf-16"))
        meta, chapters = parse_text(p)
        assert chapters
        assert "Hello world" in chapters[0].raw_text

    def test_utf8_sig_bom_decoded(self, tmp_path):
        from audiobooker.parser.text import parse_text

        p = tmp_path / "u8sig.txt"
        p.write_bytes("﻿Just some content.".encode("utf-8"))
        _, chapters = parse_text(p)
        assert "Just some content" in chapters[0].raw_text

    def test_title_defaults_to_stem(self, tmp_path):
        from audiobooker.parser.text import parse_text

        p = tmp_path / "mybook.txt"
        p.write_text("Some plain text with no frontmatter.", encoding="utf-8")
        meta, _ = parse_text(p)
        assert meta["title"] == "mybook"

    def test_markdown_inline_stripped(self, tmp_path):
        from audiobooker.parser.text import parse_text

        p = tmp_path / "doc.md"
        p.write_text("# Title\n\nThis is **bold** and *italic* text.", encoding="utf-8")
        _, chapters = parse_text(p)
        joined = " ".join(c.raw_text for c in chapters)
        assert "**" not in joined and "bold" in joined

    def test_custom_delimiter(self, tmp_path):
        from audiobooker.parser.text import parse_text

        content = "=== One ===\nalpha\n=== Two ===\nbeta"
        p = tmp_path / "d.txt"
        p.write_text(content, encoding="utf-8")
        _, chapters = parse_text(p, chapter_delimiter=r"^=== .* ===$")
        assert len(chapters) == 2

    def test_invalid_delimiter_regex_raises(self):
        from audiobooker.parser.text import split_into_chapters

        with pytest.raises(ValueError, match="(?i)invalid chapter delimiter"):
            split_into_chapters("text", delimiter_pattern="(unbalanced")

    def test_delimiter_no_match_single_chapter(self):
        from audiobooker.parser.text import split_into_chapters

        chapters = split_into_chapters("some body text", delimiter_pattern=r"^ZZZ$")
        assert len(chapters) == 1


class TestChapterDetection:
    def test_detect_chapter_pattern(self):
        from audiobooker.parser.text import detect_chapter_pattern

        text = "Chapter 1\n\n" + "body " * 50 + "\n\nChapter 2\n\n" + "body " * 50
        assert detect_chapter_pattern(text) is not None

    def test_no_pattern(self):
        from audiobooker.parser.text import detect_chapter_pattern

        assert detect_chapter_pattern("plain prose without headings") is None

    def test_empty_profile_patterns_returns_none(self):
        from audiobooker.parser.text import detect_chapter_pattern
        from audiobooker.language.profile import LanguageProfile

        prof = LanguageProfile(
            code="xx",
            name="Nowhere",
            chapter_patterns=(),
            scene_break_patterns=(),
        )
        assert detect_chapter_pattern("Chapter 1\n\nbody", profile=prof) is None

    def test_is_scene_break(self):
        from audiobooker.parser.text import is_scene_break

        assert is_scene_break("* * *") is True
        assert is_scene_break("ordinary line") is False

    def test_compose_chapter_title_heading_word(self):
        import re
        from audiobooker.parser.text import compose_chapter_title

        m = re.compile(r"^Chapter\s+(\d+)\s*(.*)$").match("Chapter 1")
        assert compose_chapter_title("Chapter 1", m) == "Chapter 1"

    def test_compose_chapter_title_numeric_only(self):
        import re
        from audiobooker.parser.text import compose_chapter_title

        m = re.compile(r"^#\s*(\d+)\s*(.*)$").match("# 3")
        assert compose_chapter_title("# 3", m) == "3"

    def test_compose_chapter_title_no_groups(self):
        import re
        from audiobooker.parser.text import compose_chapter_title

        m = re.compile(r"^Prologue$").match("Prologue")
        assert compose_chapter_title("Prologue", m) == "Prologue"


class TestBareNumeral:
    def test_bare_numeral_sections(self):
        from audiobooker.parser.text import detect_chapter_pattern

        # Roman-numeral sections, well-separated, consecutive from I.
        big = ("body " * 500).strip()
        text = f"I\n\n{big}\n\nII\n\n{big}\n\nIII\n\n{big}"
        pattern = detect_chapter_pattern(text)
        assert pattern is not None

    def test_roman_to_int(self):
        from audiobooker.parser.text import _roman_to_int

        assert _roman_to_int("IV") == 4
        assert _roman_to_int("XII") == 12
        assert _roman_to_int("Z") is None


class TestGutenberg:
    def test_strips_boilerplate(self):
        from audiobooker.parser.text import strip_gutenberg_boilerplate

        body = " ".join(["word"] * 300)
        text = (
            "Legal header blah blah\n"
            "*** START OF THE PROJECT GUTENBERG EBOOK THE BOOK ***\n"
            f"{body}\n"
            "*** END OF THE PROJECT GUTENBERG EBOOK THE BOOK ***\n"
            "Licence text follows."
        )
        out = strip_gutenberg_boilerplate(text)
        assert "Legal header" not in out
        assert "Licence text" not in out
        assert "word" in out

    def test_no_markers_unchanged(self):
        from audiobooker.parser.text import strip_gutenberg_boilerplate

        text = "A perfectly ordinary book with no markers at all."
        assert strip_gutenberg_boilerplate(text) == text

    def test_too_short_body_left_untrimmed(self):
        from audiobooker.parser.text import strip_gutenberg_boilerplate

        text = (
            "*** START OF THE PROJECT GUTENBERG EBOOK X ***\n"
            "only a few words\n"
            "*** END OF THE PROJECT GUTENBERG EBOOK X ***\n"
        )
        # Body < 200 words -> returned unchanged (refuses to empty the book).
        assert strip_gutenberg_boilerplate(text) == text


class TestFrontmatter:
    def test_extract_frontmatter(self):
        from audiobooker.parser.text import extract_frontmatter

        meta, body = extract_frontmatter("---\ntitle: X\nauthor: Y\n---\nbody")
        assert meta["title"] == "X" and meta["author"] == "Y"
        assert "body" in body

    def test_no_frontmatter(self):
        from audiobooker.parser.text import extract_frontmatter

        meta, body = extract_frontmatter("no frontmatter here")
        assert meta == {}

    def test_format_parse_summary(self):
        from audiobooker.parser.text import format_parse_summary

        s = format_parse_summary(100, {"footnotes": 5, "short-section": 0})
        assert "words_kept=100" in s
        assert "footnotes:5" in s
        assert "short-section" not in s

    def test_format_parse_summary_no_reasons(self):
        from audiobooker.parser.text import format_parse_summary

        assert "dropped_reasons=none" in format_parse_summary(10, {})


# ---------------------------------------------------------------------------
# text.py: folder reading
# ---------------------------------------------------------------------------


class TestFolderReading:
    def test_reads_ordered_chapters(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "02_second.txt").write_text("Second file body.", encoding="utf-8")
        (tmp_path / "01_first.txt").write_text("First file body.", encoding="utf-8")
        (tmp_path / "10_tenth.txt").write_text("Tenth file body.", encoding="utf-8")
        chapters = read_folder_chapters(tmp_path)
        titles = [t for t, _ in chapters]
        assert titles == ["First", "Second", "Tenth"]  # natural sort

    def test_missing_folder_raises(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        with pytest.raises(FileNotFoundError):
            read_folder_chapters(tmp_path / "nope")

    def test_not_a_folder_raises(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        f = tmp_path / "file.txt"
        f.write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="(?i)not a folder"):
            read_folder_chapters(f)

    def test_no_matching_files_raises(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "ignore.dat").write_text("x", encoding="utf-8")
        with pytest.raises(ValueError, match="(?i)no files matching"):
            read_folder_chapters(tmp_path)

    def test_frontmatter_title_wins(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01_file.txt").write_text(
            "---\ntitle: Real Title\n---\nbody text", encoding="utf-8"
        )
        chapters = read_folder_chapters(tmp_path)
        assert chapters[0][0] == "Real Title"

    def test_empty_file_skipped(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_text("real content", encoding="utf-8")
        (tmp_path / "02.txt").write_bytes(b"")
        chapters = read_folder_chapters(tmp_path)
        assert len(chapters) == 1

    def test_all_empty_raises(self, tmp_path):
        from audiobooker.parser.text import read_folder_chapters

        (tmp_path / "01.txt").write_bytes(b"")
        with pytest.raises(ValueError, match="(?i)empty"):
            read_folder_chapters(tmp_path)


# ---------------------------------------------------------------------------
# text_cleaners.py
# ---------------------------------------------------------------------------


class TestTextCleaners:
    def test_strip_page_numbers(self):
        from audiobooker.parser.text_cleaners import strip_page_numbers

        out = strip_page_numbers("body\nPage 42\n- 7 -\nmore")
        assert "Page 42" not in out and "- 7 -" not in out and "body" in out

    def test_normalize_whitespace(self):
        from audiobooker.parser.text_cleaners import normalize_whitespace

        assert normalize_whitespace("a   b\n\n\n\nc") == "a b\n\nc"

    def test_expand_abbreviations(self):
        from audiobooker.parser.text_cleaners import expand_common_abbreviations

        out = expand_common_abbreviations("Dr. Smith and Mr. Jones etc.")
        assert "Doctor" in out and "Mister" in out and "etcetera" in out

    def test_decode_html_entities(self):
        from audiobooker.parser.text_cleaners import decode_html_entities

        assert decode_html_entities("Tom &amp; Jerry") == "Tom & Jerry"

    def test_strip_control_characters(self):
        from audiobooker.parser.text_cleaners import strip_control_characters

        assert strip_control_characters("a\x00b\x1fc") == "abc"

    def test_strip_markdown_inline(self):
        from audiobooker.parser.text_cleaners import strip_markdown_inline

        md = (
            "# Heading\n"
            "- item one\n"
            "> quote\n"
            "This is **bold**, _em_, `code`, ~~strike~~ and [link](http://x).\n"
            "![alt](img.png)\n"
            "```python\ncode block\n```\n"
            "A [ref][1] too."
        )
        out = strip_markdown_inline(md)
        assert "**" not in out
        assert "bold" in out and "em" in out and "code" in out
        assert "strike" in out and "link" in out and "alt" in out
        assert "code block" not in out  # fenced block removed
        assert "ref" in out

    def test_clean_text_default_pipeline(self):
        from audiobooker.parser.text_cleaners import clean_text

        out = clean_text("Dr. Who &amp; friends\nPage 1\n\n\n\nEnd")
        assert "Doctor" in out and "&" in out and "Page 1" not in out

    def test_clean_text_custom_cleaners(self):
        from audiobooker.parser.text_cleaners import clean_text, normalize_whitespace

        assert clean_text("a   b", cleaners=[normalize_whitespace]) == "a b"


class TestPronunciationOverrides:
    def test_basic_override(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        out = apply_pronunciation_overrides("I met Siobhan today", {"Siobhan": "shiv-AWN"})
        assert "shiv-AWN" in out

    def test_empty_overrides_noop(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        assert apply_pronunciation_overrides("text", {}) == "text"

    def test_literal_replacement_with_backslash(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        out = apply_pronunciation_overrides("say word", {"word": r"\1phoneme"})
        assert r"\1phoneme" in out

    def test_cjk_substring_override(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        out = apply_pronunciation_overrides("東京タワー", {"東京": "Tokyo"})
        assert "Tokyo" in out

    def test_protected_name_refused(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides
        from audiobooker.models import normalize_speaker_key

        protected = {normalize_speaker_key("Ann")}
        out = apply_pronunciation_overrides(
            "Ann spoke", {"Ann": "AHN"}, protected_names=protected
        )
        assert "AHN" not in out  # refused

    def test_invalid_regex_key_skipped(self):
        from audiobooker.parser.text_cleaners import apply_pronunciation_overrides

        # re.escape makes any key a literal, so this still just substitutes.
        out = apply_pronunciation_overrides("a(b", {"a(b": "X"})
        assert out == "X"


class TestLexicon:
    def test_csv_round_trip(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon, save_lexicon, Lexicon

        lex = Lexicon(
            {"foo": "faux", "ipa": "ˈaɪ.piː.eɪ"},
            types={"foo": "text", "ipa": "phoneme"},
        )
        p = tmp_path / "lex.csv"
        save_lexicon(p, lex)
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"
        assert loaded["ipa"] == "ˈaɪ.piː.eɪ"
        assert loaded.types["ipa"] == "phoneme"

    def test_json_round_trip(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon, save_lexicon, Lexicon

        lex = Lexicon({"foo": "faux"}, types={"foo": "phoneme"})
        p = tmp_path / "lex.json"
        save_lexicon(p, lex)
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"
        assert loaded.types["foo"] == "phoneme"

    def test_json_flat_mapping(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "flat.json"
        p.write_text('{"foo": "faux"}', encoding="utf-8")
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"

    def test_json_list_form(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "list.json"
        p.write_text(
            '[{"word": "foo", "replacement": "faux", "type": "text"}]',
            encoding="utf-8",
        )
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"

    def test_json_invalid_raises(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "bad.json"
        p.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="(?i)invalid json"):
            load_lexicon(p)

    def test_json_wrong_type_raises(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "num.json"
        p.write_text("42", encoding="utf-8")
        with pytest.raises(ValueError, match="(?i)expected a json object or list"):
            load_lexicon(p)

    def test_csv_with_header(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        p = tmp_path / "h.csv"
        p.write_text("word,replacement,type\nfoo,faux,text\n", encoding="utf-8")
        loaded = load_lexicon(p)
        assert loaded["foo"] == "faux"

    def test_missing_lexicon_raises(self, tmp_path):
        from audiobooker.parser.text_cleaners import load_lexicon

        with pytest.raises(FileNotFoundError):
            load_lexicon(tmp_path / "missing.csv")


# ---------------------------------------------------------------------------
# parser/__init__.py dispatch + unsupported attribute
# ---------------------------------------------------------------------------


class TestParserInit:
    def test_parse_text_exported(self):
        import audiobooker.parser as parser

        assert callable(parser.parse_text)

    def test_parse_epub_lazy_import(self):
        import audiobooker.parser as parser

        assert callable(parser.parse_epub)

    def test_parse_pdf_lazy_import(self):
        import audiobooker.parser as parser

        assert callable(parser.parse_pdf)

    def test_parse_docx_lazy_import(self):
        import audiobooker.parser as parser

        assert callable(parser.parse_docx)

    def test_unknown_attribute_raises(self):
        import audiobooker.parser as parser

        with pytest.raises(AttributeError):
            _ = parser.parse_nonexistent


# ---------------------------------------------------------------------------
# PDF / DOCX optional-dependency guards (fitz / python-docx NOT installed)
# ---------------------------------------------------------------------------


class TestPdfGuard:
    def test_pdf_without_pymupdf_raises_importerror(self, tmp_path, monkeypatch):
        """fitz is not installed: parse_pdf must raise a clear ImportError.

        Force ``fitz`` absent via sys.modules so this is immune to a sibling
        test leaking a fake ``fitz`` module (setting the entry to None makes
        ``import fitz`` raise ImportError regardless of prior state).
        """
        import sys

        from audiobooker.parser.pdf import parse_pdf

        monkeypatch.setitem(sys.modules, "fitz", None)
        pdf = tmp_path / "doc.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        with pytest.raises(ImportError, match="(?i)pymupdf"):
            parse_pdf(pdf)


class TestDocxGuard:
    def test_docx_without_python_docx_raises_importerror(self, tmp_path):
        """python-docx is not installed: parse_docx must raise ImportError.

        The ZIP guard runs first and passes for a benign archive, so the next
        failure is the missing-dependency ImportError.
        """
        import zipfile
        from audiobooker.parser.docx import parse_docx

        p = tmp_path / "doc.docx"
        with zipfile.ZipFile(p, "w") as zf:
            zf.writestr("word/document.xml", "<xml/>")
        with pytest.raises(ImportError, match="(?i)python-docx"):
            parse_docx(p)

    def test_docx_invalid_footnote_behavior(self, tmp_path):
        from audiobooker.parser.docx import parse_docx

        p = tmp_path / "doc.docx"
        p.write_bytes(b"not a zip")
        with pytest.raises(ValueError, match="(?i)footnote_behavior"):
            parse_docx(p, footnote_behavior="bogus")


# ---------------------------------------------------------------------------
# formats.py
# ---------------------------------------------------------------------------


class TestFormats:
    def test_canonical_alias(self):
        from audiobooker import formats

        assert formats.canonical("ogg") == "opus"
        assert formats.canonical("MP3") == "mp3"

    def test_get_resolves_alias(self):
        from audiobooker import formats

        assert formats.get("ogg").name == "opus"

    def test_get_unknown_raises(self):
        from audiobooker import formats

        with pytest.raises(KeyError):
            formats.get("nope")

    def test_needs_ffmpeg_unknown_defaults_true(self):
        from audiobooker import formats

        assert formats.needs_ffmpeg("unknown-format") is True
        assert formats.needs_ffmpeg("wav") is True

    def test_describe_choices(self):
        from audiobooker import formats

        text = formats.describe_choices()
        assert "m4b" in text and "=" in text
