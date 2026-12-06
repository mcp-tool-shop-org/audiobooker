# audiobooker: how it works

Mapped at 2026-12-06 from commit 930118a by Atlas 1.28.0.

## What this is

10 parts, mostly Python (134 files), CSS (2), JavaScript (2), TypeScript (2) and Astro (1). Work enters through 7 doors; CI and Publish to GHCR each reach 3 parts, and CI is followed because a pull request goes through it. It publishes to PyPI, @mcptoolshop/audiobooker to npm, and a container image. It deploys a site to GitHub Pages. People run audiobooker. Other repositories use the Audiobooker action.

## What changed since 2026-12-05 (d84a28d)

- CI now also checks tools/.
- Deploy site to GitHub Pages now also starts on a pull request to main touching 2 paths.
- Release now also runs audiobooker/cli.py and audiobooker/renderer/progress.py.
- 3 files added and 41 changed content, across 5 parts.

## What comes in

1. **CI.** On a pull request to main; on a push to main touching 6 paths; or by hand. Runs audiobooker/__init__.py, audiobooker/casting/voice_registry.py, audiobooker/casting/voice_suggester.py and 99 more; checks audiobooker/ and tools/.
2. **Publish to GHCR.** When a release is published; or by hand. Runs audiobooker/cli.py; packs LICENSE, README.md, audiobooker/ and 1 more into an image. On a release event, it also runs tools/read_project_version.py.
3. **Release.** When a release is published; or by hand. On a release event, it runs audiobooker/cli.py, audiobooker/renderer/progress.py and tools/read_project_version.py.
4. **Deploy site to GitHub Pages.** On a pull request to main touching 2 paths; on a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
5. **Audiobooker** (an action other repositories use). Runs audiobooker/cli.py and tools/read_project_version.py.
6. **audiobooker** (a command people run, from npm/package.json). Runs npm/bin/audiobooker.js.
7. **audiobooker** (a command people run, from pyproject.toml). Runs audiobooker/cli.py.

## What happens through CI

1. The workflow runs 17 files in audiobooker, tests/ in tests, and tools/check_ci_policy.py and tools/check_pyright_gate.py in tools; it checks audiobooker/ in audiobooker and tools/ in tools.
   1. Inside audiobooker/nlp/speaker_resolver.py, `suggest_aliases` does, in order: `get_profile` and `BookNLPAdapter`.
   2. Inside audiobooker/renderer/engine.py, `render_project_detailed` does, in order:
      1. `get`
      2. `check_ffmpeg`
      3. `_resolve_loudnorm_profile`
      4. `get_cache_root`
      5. `get_manifest_path`
      6. `render_params_hash`
      7. `load_manifest`
      8. `CacheManifest`
      9. `RenderProgressTracker`
      10. `RenderFailureReport`
      11. `chapter_text_hash`
      12. `casting_hash`, and 2 more
   3. Inside audiobooker/renderer/output.py, `assemble_m4b` does, in order: `RealFFmpegRunner` and `RealFFmpegRunner`.
2. It writes to tools/pyright_baseline.txt.
3. It uploads coverage to Codecov.

## Who reads the results

- **tools/pyright_baseline.txt** is read by tools/check_ci_policy.py.

## The other doors

**Publish to GHCR** runs audiobooker/cli.py, packs LICENSE, README.md, audiobooker/ and 1 more into an image, runs tools/read_project_version.py on a release event, and publishes a container image on a release event.

**Release** runs audiobooker/cli.py, audiobooker/renderer/progress.py and tools/read_project_version.py on a release event, writes to npm/CHANGELOG.md, which is not tracked, and publishes to PyPI and @mcptoolshop/audiobooker to npm on a release event.

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site on a push to main or by hand.

**Audiobooker** (an action other repositories use) runs audiobooker/cli.py and tools/read_project_version.py.

**audiobooker** (a command people run, from npm/package.json) runs npm/bin/audiobooker.js.

**audiobooker** (a command people run, from pyproject.toml) runs audiobooker/cli.py.

## What breaks what

- **audiobooker** is imported by 1 part (examples), and by 1 more only from tests, is run as a child process by 1 part (tools), and sits on the path of 5 doors.
- **tools** is imported by no other part and sits on the path of 4 doors.

## What tends to change together

- **audiobooker/parser/epub.py** and **audiobooker/parser/pdf.py** changed together in 8 of 10 commits, inside the audiobooker part.
- **audiobooker/parser/pdf.py** and **audiobooker/parser/text.py** changed together in 6 of 9 commits, inside the audiobooker part.
- **tools/check_ci_policy.py** and **tools/check_pyright_gate.py** changed together in 6 of 9 commits, inside the tools part.
- **audiobooker/renderer/cache_manifest.py** and **audiobooker/renderer/hash_utils.py** changed together in 5 of 8 commits, inside the audiobooker part.
- **audiobooker/parser/docx.py** and **audiobooker/parser/pdf.py** changed together in 5 of 9 commits, inside the audiobooker part.

Confidence is low: fewer than 25 source files reach 10 revisions in the window.

Window: 180 days; a pair counts from 3 shared commits, since 6 source files reach 10 revisions; the floor rises to 10 when 25 do.

## What no test touches

- **examples** is imported by no test.
- **tools** is imported by no test.

## Written but never read

Every written place has a reader.

## Helpers that look duplicated

No two parts export a helper that looks alike.

## Generated, never hand-edited

- **tools/pyright_baseline.txt** has a block written by tools/check_pyright_gate.py.

## Hand-authored

People write .github/, docs/, npm/, the repository root and site/. The data in assets/ is written by no code this map names; 5 writes with paths built at run time may land here.

## Where to start

.github/workflows/ci.yml → audiobooker/cli.py → audiobooker/renderer/engine.py → audiobooker/__init__.py → audiobooker/models.py → audiobooker/formats.py

Read those in order to follow one pull request end to end.

Beside the path, audiobooker/renderer/engine.py also calls audiobooker/renderer/output.py, audiobooker/renderer/cache_manifest.py, audiobooker/renderer/hash_utils.py, audiobooker/renderer/progress.py and 1 more file.

## What this map cannot see

- 14 import sites name a declared dependency that shares its name with a local module (docx); they are read as the dependency, which is not in this repository.
- 7 imports could not be resolved: `audiobooker/cli.py` imports a path built at run time, twice; `audiobooker/language/profile.py` imports a path built at run time; `tests/test_feat_f5_cli.py` imports a path built at run time; and 3 more.
- 5 writes and 6 reads use paths built at run time and are not named here.
- 1 write goes to places this repository does not track, so it is not listed as generated.
- 27 writes and 41 reads go to a path their caller passes, not to this repository.
- 3 writes and 5 reads go to the home directory (.local/, AppData/ and audiobooker/) or a path their caller passes, not to this repository.
- 1 write and 3 reads go to the home directory (.config/, AppData/ and audiobooker/), not to this repository.
- 3 reads go to the directory the command is run in, not to this repository.
- 1 read goes to the directory the command is run in (.audiobookerrc) or the home directory (.audiobookerrc), not to this repository.
- 4 commands are built at run time and not followed.
- Statistics confidence is low: fewer than 25 source files reach 10 revisions in the window.

Regenerate with `npx --yes @dogfood-lab/atlas map`.
