"""Session 5 adversarial parser-security tests.

Covers the fail-closed resource ceilings added this wave:

  * EPUB/DOCX ZIP-bomb guard (high expansion ratio, over-entry-count, over
    total-uncompressed) via the shared ``audiobooker.parser.zip_guard`` helper
    AND through ``parse_epub`` / ``parse_docx``;
  * PDF page-count and chapter-count ceilings via a synthetic/mocked ``fitz``;
  * malformed / truncated archive handling.

Everything here runs in the CI ``[dev]``-only environment: ``fitz`` and
``python-docx`` are NOT installed, so PDF tests mock ``fitz`` and the DOCX
ZIP-bomb guard is exercised BEFORE python-docx would be imported (it is refused
regardless of whether python-docx is present). Synthetic ZIPs are built with the
stdlib ``zipfile`` module.
"""

from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path

import pytest

from audiobooker.parser import pdf as pdf_mod
from audiobooker.parser.docx import parse_docx
from audiobooker.parser.zip_guard import check_zip_safety


# ---------------------------------------------------------------------------
# Synthetic-archive builders
# ---------------------------------------------------------------------------


def _write_ratio_bomb(path: Path, payload_mb: int = 5, entries: int = 1) -> Path:
    """A ZIP whose entries are huge-but-trivially-compressible (zeros)."""
    data = b"\x00" * (payload_mb * 1024 * 1024)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(entries):
            zf.writestr(f"big_{i}.bin", data)
    return path


def _write_many_entries(path: Path, n: int) -> Path:
    """A ZIP with ``n`` tiny stored entries (entry-count bomb)."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        for i in range(n):
            zf.writestr(f"f{i}.txt", b"x")
    return path


def _write_plain_zip(path: Path, entries: int = 3) -> Path:
    """A small, benign ZIP that must pass the guard untouched."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(entries):
            zf.writestr(f"doc_{i}.txt", b"hello world " * 20)
    return path


# ---------------------------------------------------------------------------
# check_zip_safety — the shared helper (no optional deps needed)
# ---------------------------------------------------------------------------


class TestZipGuardHelper:
    def test_benign_zip_passes(self, tmp_path):
        p = _write_plain_zip(tmp_path / "ok.zip")
        # Must not raise.
        check_zip_safety(p, label="EPUB")

    def test_ratio_bomb_refused(self, tmp_path):
        p = _write_ratio_bomb(tmp_path / "bomb.zip", payload_mb=5)
        with pytest.raises(ValueError, match="(?i)zip bomb|expands"):
            check_zip_safety(p, label="EPUB")

    def test_over_entry_count_refused(self, tmp_path):
        p = _write_many_entries(tmp_path / "many.zip", n=50)
        with pytest.raises(ValueError, match="(?i)too many entries"):
            check_zip_safety(p, label="EPUB", max_entries=10)

    def test_over_total_uncompressed_refused(self, tmp_path):
        # Two 2 KB stored entries (ratio ~1x) => caught by the TOTAL cap, not
        # the ratio cap, when the total ceiling is tiny.
        p = tmp_path / "total.zip"
        with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("a.bin", b"a" * 2048)
            zf.writestr("b.bin", b"b" * 2048)
        with pytest.raises(ValueError, match="(?i)too much data|uncompressed"):
            check_zip_safety(p, label="DOCX", max_total_uncompressed=1000)

    def test_zero_byte_stored_entries_do_not_divide_by_zero(self, tmp_path):
        p = tmp_path / "empties.zip"
        with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
            zf.writestr("empty1.txt", b"")
            zf.writestr("empty2.txt", b"")
            zf.writestr("dir/", b"")
        # No raise, no ZeroDivisionError.
        check_zip_safety(p, label="EPUB")

    def test_truncated_archive_returns_quietly(self, tmp_path):
        """A non-ZIP / truncated file is left for the real parser to diagnose."""
        p = tmp_path / "truncated.epub"
        p.write_bytes(b"PK\x03\x04 truncated not a real zip")
        # Must not raise — the downstream parser reframes BadZipFile.
        check_zip_safety(p, label="EPUB")

    def test_configurable_ratio_threshold(self, tmp_path):
        p = _write_ratio_bomb(tmp_path / "ratio.zip", payload_mb=3)
        # A generous ratio ceiling lets the same archive through; the cap is
        # configurable (service embedders can tighten/loosen it).
        check_zip_safety(
            p, label="EPUB", max_ratio=10_000_000, max_total_uncompressed=10**12
        )


# ---------------------------------------------------------------------------
# DOCX — guard runs BEFORE python-docx is imported (so it fires in dev)
# ---------------------------------------------------------------------------


class TestDocxZipGuard:
    def test_docx_ratio_bomb_refused_without_python_docx(self, tmp_path):
        """A .docx zip bomb is refused even though python-docx isn't installed."""
        p = _write_ratio_bomb(tmp_path / "bomb.docx", payload_mb=5)
        with pytest.raises(ValueError, match="(?i)zip bomb|expands|too much data"):
            parse_docx(p)

    def test_docx_truncated_passes_guard_then_imports(self, tmp_path):
        """A truncated .docx passes the guard quietly; parse then fails later.

        Without python-docx installed the later failure is ImportError; the
        point here is that the guard itself does NOT raise on a non-ZIP file
        (it leaves diagnosis to the real parser).
        """
        p = tmp_path / "truncated.docx"
        p.write_bytes(b"PK\x03\x04 truncated not a real docx")
        with pytest.raises((ImportError, ValueError)):
            parse_docx(p)


# ---------------------------------------------------------------------------
# EPUB — guard fires through parse_epub (ebooklib is in the dev extra)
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


class TestEpubZipGuard:
    @requires_ebooklib
    def test_epub_ratio_bomb_refused(self, tmp_path):
        from audiobooker.parser.epub import parse_epub

        p = _write_ratio_bomb(tmp_path / "bomb.epub", payload_mb=5)
        with pytest.raises(ValueError, match="(?i)zip bomb|expands"):
            parse_epub(p)

    @requires_ebooklib
    def test_epub_truncated_still_raises_valueerror(self, tmp_path):
        """A truncated EPUB passes the guard quietly, then ebooklib rejects it."""
        from audiobooker.parser.epub import parse_epub

        p = tmp_path / "truncated.epub"
        p.write_bytes(b"PK\x03\x04 not a real epub")
        with pytest.raises(ValueError):
            parse_epub(p)


# ---------------------------------------------------------------------------
# PDF — page/chapter ceilings via a mocked fitz
# ---------------------------------------------------------------------------


class _FakePage:
    def __init__(self, text):
        self._text = text

    def get_text(self, _mode):
        return self._text


class _FakeDoc:
    def __init__(self, pages, metadata=None):
        self._pages = pages
        self.metadata = metadata or {}
        self.closed = False

    def __len__(self):
        return len(self._pages)

    def __getitem__(self, i):
        return self._pages[i]

    def close(self):
        self.closed = True


def _install_fake_fitz(monkeypatch, doc):
    fake = types.ModuleType("fitz")
    fake.open = lambda *_a, **_k: doc
    monkeypatch.setitem(sys.modules, "fitz", fake)


class TestPdfCeilings:
    def test_over_page_count_refused(self, tmp_path, monkeypatch):
        doc = _FakeDoc(pages=[_FakePage("word " * 60) for _ in range(5)])
        _install_fake_fitz(monkeypatch, doc)
        pdf = tmp_path / "huge.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with pytest.raises(ValueError, match="(?i)too many pages"):
            pdf_mod.parse_pdf(pdf, min_chapter_words=1, max_pages=2)
        # The handle must still be closed even on the guard path.
        assert doc.closed is True

    def test_normal_page_count_unaffected(self, tmp_path, monkeypatch):
        doc = _FakeDoc(pages=[_FakePage("word " * 60) for _ in range(3)])
        _install_fake_fitz(monkeypatch, doc)
        pdf = tmp_path / "ok.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        _meta, chapters = pdf_mod.parse_pdf(pdf, min_chapter_words=1, max_pages=10_000)
        assert chapters

    def test_over_chapter_count_refused(self, tmp_path, monkeypatch):
        # One page with many isolated "Chapter N" headings -> many chapters.
        body = "\n\n".join(f"Chapter {i}\n\nword{i}" for i in range(1, 31))
        doc = _FakeDoc(pages=[_FakePage(body)])
        _install_fake_fitz(monkeypatch, doc)
        pdf = tmp_path / "exploded.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")

        with pytest.raises(ValueError, match="(?i)implausible number of chapters"):
            pdf_mod.parse_pdf(pdf, min_chapter_words=1, max_chapters=10)

    def test_page_and_chapter_constants_exist(self):
        assert pdf_mod._MAX_PDF_PAGES == 10_000
        assert pdf_mod._MAX_PDF_CHAPTERS == 50_000
