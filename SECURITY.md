# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 3.0.x   | Yes       |
| 2.x     | No — upgrade to 3.0.x |
| 1.x     | No — upgrade to 3.0.x |
| < 1.0   | No        |

This table had no row for the 2.x line at all while 2.1.1 was the published
version on both PyPI and npm, so it named 1.0.x as the supported release long
after 1.x stopped being shipped. It is updated as part of the release now, not
as part of the next audit that notices.

audiobooker is a small project: fixes land on the latest minor and are released
from there. Upgrading within 3.x has no breaking changes; the 2.x → 3.0 step
does have some, and they are listed in the CHANGELOG.

## Reporting a Vulnerability

**Email:** 64996768+mcp-tool-shop@users.noreply.github.com

Please include:
- Description of the vulnerability
- Steps to reproduce
- Potential impact

**Response timeline:**
- Acknowledgment: within 48 hours
- Assessment: within 7 days
- Fix (if confirmed): within 30 days

## Scope

Audiobooker is a **CLI tool** for converting books — EPUB, PDF, DOCX, TXT, Markdown, and folders of per-chapter text/Markdown files — into narrated audiobooks.
- **Data accessed:** Reads EPUB, PDF, DOCX, TXT, and Markdown files (and folders of per-chapter text/Markdown files) from the local filesystem. Writes audio files (M4B/MP3) and cache manifests to output directories. Optionally uses voice-soundboard for TTS rendering and FFmpeg for audio assembly.
- **Data NOT accessed:** No network requests. No telemetry. No user data storage. No credentials or tokens.
- **Permissions required:** Read access to input book files. Write access to output directories. Optional: FFmpeg binary on PATH for audio assembly.
