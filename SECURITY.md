# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 3.1.x   | Yes       |
| 3.0.x   | No — upgrade to 3.1.x |
| 2.x     | No — upgrade to 3.1.x |
| 1.x     | No — upgrade to 3.1.x |
| < 1.0   | No        |

This table had no row for the 2.x line at all while 2.1.1 was the published
version on both PyPI and npm, so it named 1.0.x as the supported release long
after 1.x stopped being shipped. It is updated as part of the release now, not
as part of the next audit that notices.

audiobooker is a small project: fixes land on the latest minor and are released
from there. Upgrading within 3.x has no breaking changes; the 2.x → 3.0 step
does have some, and they are listed in the CHANGELOG.

## Reporting a Vulnerability

Please report security vulnerabilities privately via [GitHub Security Advisories](https://github.com/mcp-tool-shop-org/audiobooker/security/advisories/new) (preferred) or by email at **64996768+mcp-tool-shop@users.noreply.github.com**.

Please do not open public GitHub issues for undisclosed security vulnerabilities.

Please include:
- Description of the vulnerability
- Steps to reproduce
- Potential impact

**Response timeline:**
- Acknowledgment: within 48 hours
- Assessment: within 7 days
- Coordinated disclosure / fix window: within 90 days (target fix within 30 days when confirmed)

## Scope

Audiobooker is a **CLI tool** for converting books — EPUB, PDF, DOCX, TXT, Markdown, and folders of per-chapter text/Markdown files — into narrated audiobooks.
- **Data accessed:** Reads EPUB, PDF, DOCX, TXT, and Markdown files (and folders of per-chapter text/Markdown files) from the local filesystem. Writes audio files (M4B/MP3) and cache manifests to output directories. Optionally uses voice-soundboard for TTS rendering and FFmpeg for audio assembly.
- **Data NOT accessed:** No network requests. No telemetry. No user data storage. No credentials or tokens.
- **Permissions required:** Read access to input book files. Write access to output directories. Optional: FFmpeg binary on PATH for audio assembly.

## Embedding in Services

The CLI's threat model assumes the person running it chose the book and the
config. When you embed the library in a **service** that ingests books from
untrusted users, that assumption no longer holds: the book file **and any
config that travels with it** are attacker-controlled input. The hardening
below is designed for exactly this case.

- **Untrusted-input threat model.** Treat every uploaded book, and any
  `.audiobookerrc` / `[tool.audiobooker]` table shipped alongside it, as
  hostile. The goal is that a malicious input can waste only bounded resources
  and can never change *what code runs* or *what files are read*.
- **`trust_project_config=False` by default.** `config_file.load_config(...)`,
  `load_config_report(...)` and the CLI `--trust-project-config` flag default to
  **not** trusting a project-local config. Privileged keys —
  `tts_engine` (loads an engine entry-point / arbitrary code), `compile_workers`,
  `parallel_compile`, `booknlp_mode`, `utterance_cache`, and the external-path
  section keys `casting` / `lexicon` — are ignored (with a warning) when they
  come from a project-local config. Safe *formatting* preferences
  (`language_code`, `output_format`, `bitrate`, pauses, `global_speed`, emotion
  preset, …) still apply, and the operator's own `~/.audiobookerrc` stays
  trusted. **Do not pass `trust_project_config=True` for user-supplied books.**
- **Parser resource ceilings.** All parsers enforce a 200 MB on-disk byte cap.
  EPUB/DOCX additionally run a fail-closed **ZIP-bomb guard** (see
  `audiobooker/parser/zip_guard.py`) that inspects the ZIP central directory
  **before** any entry is decompressed and refuses an archive with too many
  entries, too large a total uncompressed size, or an implausible per-entry
  compression ratio. PDF enforces configurable **page** (`max_pages`, default
  10,000) and **chapter** (`max_chapters`, default 50,000) ceilings. Untrusted
  document XML is parsed with entity resolution, DTD loading, and network access
  disabled (XXE / billion-laughs defense).
- **Inject verified engines, not dynamic strings.** In a service, construct and
  pass a vetted `TTSEngine` instance directly rather than resolving a
  `tts_engine` entry-point *name* from untrusted input — an attacker-chosen name
  resolves to and imports arbitrary installed code. (This is precisely why
  `tts_engine` is a gated privileged key above.)
- **Run parsing in a bounded worker.** Even with the guards above, parse
  untrusted books inside a **time- and memory-bounded worker subprocess** (e.g.
  an OS `rlimit` on address space and CPU, plus a wall-clock timeout) so a
  pathological-but-valid document cannot stall or starve the host process.
- **Run unprivileged.** The published GHCR container runs as **non-root UID
  1000**. Keep it that way: never add `USER root`, and mount input/output
  volumes with the narrowest permissions the job needs.
