"""Tests for voice provenance/disclosure schemas (613a85ca) and container release wiring (5893f868)."""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from pathlib import Path

import pytest

from audiobooker import (
    AudiobookProject,
    BookMetadata,
    CastingTable,
    Character,
    VALID_CONSENT_STATUSES,
    VoiceProvenance,
    compute_file_sha256,
    validate_voice_provenance,
    verify_voice_digest,
)
from audiobooker.models import DEFAULT_SYNTHETIC_VOICE_STATEMENT
from audiobooker.renderer.cache_manifest import CacheManifest, ChapterCacheEntry
from audiobooker.renderer.output import _metadata_ffmetadata_lines, _metadata_mp3_args

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
VALID_SHA256 = "a" * 64
UPPER_SHA256 = "A" * 64


# ---------------------------------------------------------------------------
# 613a85ca: VoiceProvenance, digests, Character, BookMetadata, CacheManifest
# ---------------------------------------------------------------------------


class TestVoiceProvenanceModel:
    """Unit tests for VoiceProvenance validation and serialization."""

    def test_empty_provenance_defaults(self):
        prov = VoiceProvenance()
        assert prov.is_empty() is True
        assert prov.to_dict() == {}
        assert prov.is_complete() is False
        assert prov.missing_fields() == [
            "consent_status",
            "license",
            "sha256",
            "synthetic",
        ]

    def test_complete_provenance_roundtrip_and_sha_normalization(self):
        prov = VoiceProvenance(
            consent_status="granted",
            consent_reference="consent:actor-042",
            license="Apache-2.0",
            sha256=UPPER_SHA256,
            synthetic=True,
            source_url="https://example.org/voices/af_bella",
            model_version="kokoro-v1.0",
        )
        assert prov.is_empty() is False
        assert prov.sha256 == VALID_SHA256
        assert prov.is_complete() is True
        assert prov.missing_fields() == []

        data = prov.to_dict()
        assert data == {
            "consent_status": "granted",
            "consent_reference": "consent:actor-042",
            "license": "Apache-2.0",
            "sha256": VALID_SHA256,
            "synthetic": True,
            "source_url": "https://example.org/voices/af_bella",
            "model_version": "kokoro-v1.0",
        }
        restored = VoiceProvenance.from_dict(data)
        assert restored == prov

    @pytest.mark.parametrize("status", sorted(VALID_CONSENT_STATUSES))
    def test_all_valid_consent_statuses_accepted(self, status):
        prov = VoiceProvenance(consent_status=status)
        assert prov.consent_status == status

    def test_non_compliant_consent_statuses_flagged_in_missing_fields(self):
        for bad_status in ("unknown", "revoked"):
            prov = VoiceProvenance(
                consent_status=bad_status,
                license="CC-BY-4.0",
                sha256=VALID_SHA256,
                synthetic=True,
            )
            assert prov.is_complete() is False
            assert prov.missing_fields() == [f"consent_status ({bad_status})"]

    def test_fallback_license_satisfies_missing_license(self):
        prov = VoiceProvenance(
            consent_status="self_owned",
            sha256=VALID_SHA256,
            synthetic=False,
        )
        assert prov.missing_fields() == ["license"]
        assert prov.missing_fields(fallback_license="MIT") == []
        assert prov.is_complete(fallback_license="MIT") is True

    def test_invalid_consent_status_raises(self):
        with pytest.raises(ValueError, match="consent_status"):
            VoiceProvenance(consent_status="verbal")

    @pytest.mark.parametrize("bad_sha", ["abc123", "z" * 64, "", 12345])
    def test_invalid_sha256_raises(self, bad_sha):
        with pytest.raises(ValueError, match="sha256"):
            VoiceProvenance(sha256=bad_sha)  # type: ignore[arg-type]

    def test_invalid_synthetic_type_raises(self):
        with pytest.raises(ValueError, match="synthetic"):
            VoiceProvenance(synthetic="yes")  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "field_name",
        ["consent_reference", "license", "source_url", "model_version"],
    )
    def test_empty_or_null_byte_string_fields_raise(self, field_name):
        with pytest.raises(ValueError, match=field_name):
            VoiceProvenance(**{field_name: "   "})
        with pytest.raises(ValueError, match="null bytes"):
            VoiceProvenance(**{field_name: "ok\x00bad"})

    def test_from_dict_rejects_non_dict(self):
        with pytest.raises(ValueError, match="must be a dict"):
            VoiceProvenance.from_dict(["not", "a", "dict"])  # type: ignore[arg-type]


class TestVoiceDigestHelpers:
    """Tests for compute_file_sha256 and verify_voice_digest."""

    def test_compute_and_verify_digest(self, tmp_path: Path):
        asset = tmp_path / "voice.onnx"
        payload = b"voice-weights-bytes-" * 4096
        asset.write_bytes(payload)
        expected = hashlib.sha256(payload).hexdigest()

        assert compute_file_sha256(asset) == expected
        assert verify_voice_digest(asset, expected) is True
        assert verify_voice_digest(asset, expected.upper()) is True
        assert verify_voice_digest(asset, "0" * 64) is False

    def test_verify_digest_rejects_malformed_expected(self, tmp_path: Path):
        asset = tmp_path / "voice.onnx"
        asset.write_bytes(b"data")
        with pytest.raises(ValueError, match="64-character hex"):
            verify_voice_digest(asset, "not-a-sha")


class TestCharacterAndCastingProvenance:
    """Backward compatibility and round-trip tests for Character + CastingTable."""

    def test_character_without_provenance_omits_key(self):
        char = Character(name="Alice", voice="af_bella")
        data = char.to_dict()
        assert "voice_provenance" not in data
        restored = Character.from_dict(data)
        assert restored.voice_provenance is None

    def test_character_accepts_dict_and_rejects_invalid_type(self):
        char = Character(
            name="Alice",
            voice="af_bella",
            voice_provenance={"consent_status": "granted", "synthetic": True},  # type: ignore[arg-type]
        )
        assert isinstance(char.voice_provenance, VoiceProvenance)
        assert char.voice_provenance.consent_status == "granted"

        with pytest.raises(ValueError, match="voice_provenance"):
            Character(name="Bad", voice="af_bella", voice_provenance=123)  # type: ignore[arg-type]

    def test_character_provenance_roundtrip(self):
        prov = VoiceProvenance(
            consent_status="documented",
            license="CC-BY-4.0",
            sha256=VALID_SHA256,
            synthetic=True,
        )
        char = Character(name="Alice", voice="af_bella", voice_provenance=prov)
        data = char.to_dict()
        assert data["voice_provenance"] == prov.to_dict()
        restored = Character.from_dict(data)
        assert restored.voice_provenance == prov

    def test_casting_table_cast_preserves_and_updates_provenance(self):
        table = CastingTable()
        prov = VoiceProvenance(
            consent_status="granted",
            license="Apache-2.0",
            sha256=VALID_SHA256,
            synthetic=True,
        )
        table.cast("Alice", "af_bella", emotion="warm", voice_provenance=prov)
        assert table.characters["alice"].voice_provenance == prov

        # Re-casting without voice_provenance preserves existing provenance
        table.cast("Alice", "af_bella", emotion="calm")
        assert table.characters["alice"].voice_provenance == prov

        # Updating via dict works
        table.cast(
            "Alice",
            "af_bella",
            voice_provenance={"consent_status": "self_owned", "synthetic": False},
        )
        assert table.characters["alice"].voice_provenance is not None
        assert table.characters["alice"].voice_provenance.consent_status == "self_owned"
        assert table.characters["alice"].voice_provenance.synthetic is False


class TestBookMetadataDisclosure:
    """Tests for synthetic-voice disclosure and voice license in BookMetadata."""

    def test_legacy_metadata_omits_new_keys_when_default(self):
        meta = BookMetadata(genre="Sci-Fi")
        data = meta.to_dict()
        assert "synthetic_voice_disclosure" not in data
        assert "synthetic_voice_statement" not in data
        assert "voice_license" not in data
        assert meta.effective_disclosure_statement() == ""

        restored = BookMetadata.from_dict(data)
        assert restored.synthetic_voice_disclosure is False
        assert restored.synthetic_voice_statement == ""
        assert restored.voice_license == ""

    def test_disclosure_default_and_custom_statement_roundtrip(self):
        meta_default = BookMetadata(synthetic_voice_disclosure=True, voice_license="Apache-2.0")
        assert meta_default.effective_disclosure_statement() == DEFAULT_SYNTHETIC_VOICE_STATEMENT
        restored = BookMetadata.from_dict(meta_default.to_dict())
        assert restored.synthetic_voice_disclosure is True
        assert restored.voice_license == "Apache-2.0"

        meta_custom = BookMetadata(
            synthetic_voice_disclosure=True,
            synthetic_voice_statement="Narrated by licensed AI voices.",
        )
        assert meta_custom.effective_disclosure_statement() == "Narrated by licensed AI voices."
        restored_custom = BookMetadata.from_dict(meta_custom.to_dict())
        assert restored_custom.synthetic_voice_statement == "Narrated by licensed AI voices."

    def test_metadata_validation_errors(self):
        with pytest.raises(ValueError, match="synthetic_voice_disclosure"):
            BookMetadata(synthetic_voice_disclosure="yes")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="synthetic_voice_statement"):
            BookMetadata(synthetic_voice_statement=123)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="voice_license"):
            BookMetadata(voice_license=456)  # type: ignore[arg-type]

    def test_output_metadata_embeds_disclosure_and_license(self):
        meta = BookMetadata(
            narrator_name="AI Cast",
            synthetic_voice_disclosure=True,
            voice_license="CC-BY-4.0",
        )
        ff_lines = _metadata_ffmetadata_lines(meta)
        assert any(
            line.startswith("SYNTHETIC_VOICE_DISCLOSURE=")
            and "synthetic" in line.lower()
            for line in ff_lines
        )
        assert "VOICE_LICENSE=CC-BY-4.0" in ff_lines

        mp3_args = _metadata_mp3_args(meta)
        assert f"SYNTHETIC_VOICE_DISCLOSURE={DEFAULT_SYNTHETIC_VOICE_STATEMENT}" in mp3_args
        assert "VOICE_LICENSE=CC-BY-4.0" in mp3_args


class TestCacheManifestProvenance:
    """Tests for additive provenance & disclosure fields on CacheManifest."""

    def test_legacy_manifest_omits_unset_provenance_keys(self):
        manifest = CacheManifest(
            book_title="Legacy Book",
            chapters=[
                ChapterCacheEntry(
                    chapter_index=0,
                    text_hash="t",
                    casting_hash="c",
                    render_params_hash="r",
                    wav_path="/tmp/ch0.wav",
                )
            ],
        )
        data = manifest.to_dict()
        assert "voice_provenance" not in data
        assert "synthetic_voice_disclosure" not in data
        assert "synthetic_voice_statement" not in data

        restored = CacheManifest.from_dict(data)
        assert restored.voice_provenance == {}
        assert restored.synthetic_voice_disclosure is None
        assert restored.synthetic_voice_statement == ""

    def test_manifest_with_provenance_roundtrip(self):
        prov_dict = VoiceProvenance(
            consent_status="granted",
            license="Apache-2.0",
            sha256=VALID_SHA256,
            synthetic=True,
        ).to_dict()
        manifest = CacheManifest(
            book_title="AI Book",
            voice_provenance={"af_bella": prov_dict},
            synthetic_voice_disclosure=True,
            synthetic_voice_statement="Synthetic voices used.",
        )
        data = manifest.to_dict()
        assert data["voice_provenance"] == {"af_bella": prov_dict}
        assert data["synthetic_voice_disclosure"] is True
        assert data["synthetic_voice_statement"] == "Synthetic voices used."

        restored = CacheManifest.from_dict(data)
        assert restored.voice_provenance == {"af_bella": prov_dict}
        assert restored.synthetic_voice_disclosure is True
        assert restored.synthetic_voice_statement == "Synthetic voices used."


class TestValidateVoiceProvenanceAndProjectPersistence:
    """End-to-end tests for validate_voice_provenance, project save/load, and cast export/import."""

    def test_validate_voice_provenance_reports_missing_and_disclosure_gaps(self):
        project = AudiobookProject(title="Compliance Test")
        project.cast("narrator", "af_heart")
        project.cast(
            "Alice",
            "af_bella",
            voice_provenance=VoiceProvenance(
                consent_status="granted",
                license="Apache-2.0",
                sha256=VALID_SHA256,
                synthetic=True,
            ),
        )

        issues = project.validate_voice_provenance()
        assert any("narrator" in msg and "missing voice provenance" in msg for msg in issues)
        assert any("synthetic_voice_disclosure" in msg for msg in issues)

    def test_validate_voice_provenance_passes_when_complete(self):
        project = AudiobookProject(
            title="Compliant Book",
            metadata=BookMetadata(
                synthetic_voice_disclosure=True,
                voice_license="Apache-2.0",
            ),
        )
        project.cast(
            "narrator",
            "af_heart",
            voice_provenance=VoiceProvenance(
                consent_status="public_domain",
                sha256=VALID_SHA256,
                synthetic=True,
            ),
        )
        assert project.validate_voice_provenance() == []

    def test_validate_voice_provenance_incomplete_character(self):
        table = CastingTable()
        table.cast(
            "Bob",
            "bm_george",
            voice_provenance=VoiceProvenance(consent_status="revoked", synthetic=True),
        )
        issues = validate_voice_provenance(table)
        assert len(issues) == 1
        assert "consent_status (revoked)" in issues[0]
        assert "license" in issues[0]
        assert "sha256" in issues[0]

    def test_project_save_load_and_casting_json_roundtrip(self, tmp_path: Path):
        prov = VoiceProvenance(
            consent_status="granted",
            consent_reference="release-form-99",
            license="Apache-2.0",
            sha256=VALID_SHA256,
            synthetic=True,
        )
        project = AudiobookProject(
            title="Roundtrip Book",
            metadata=BookMetadata(
                synthetic_voice_disclosure=True,
                synthetic_voice_statement="AI voices disclosed.",
                voice_license="Apache-2.0",
            ),
        )
        project.cast("narrator", "af_heart", voice_provenance=prov)

        proj_file = tmp_path / "book.audiobooker"
        project.save(proj_file)
        loaded = AudiobookProject.load(proj_file)
        assert loaded.metadata.synthetic_voice_disclosure is True
        assert loaded.metadata.synthetic_voice_statement == "AI voices disclosed."
        assert loaded.metadata.voice_license == "Apache-2.0"
        assert loaded.casting.characters["narrator"].voice_provenance == prov
        assert loaded.validate_voice_provenance() == []

        cast_json = tmp_path / "cast.json"
        loaded.export_casting(cast_json, fmt="json")
        raw_cast = json.loads(cast_json.read_text(encoding="utf-8"))
        assert raw_cast[0]["voice_provenance"] == prov.to_dict()

        other = AudiobookProject(title="Other")
        other.import_casting(cast_json, fmt="json")
        assert other.casting.characters["narrator"].voice_provenance == prov


# ---------------------------------------------------------------------------
# 5893f868: Release -> Docker GHCR workflow wiring & safety invariants
# ---------------------------------------------------------------------------


class TestReleaseDockerWorkflowWiring:
    """Verify release.yml invokes docker.yml cleanly without cache-poisoning or main :latest bugs."""

    def test_release_yml_calls_docker_workflow_after_publish_release(self):
        text = (REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        assert "publish-docker:" in text
        assert "needs: [publish-release]" in text
        assert "uses: ./.github/workflows/docker.yml" in text
        assert "packages: write" in text

    def test_docker_yml_supports_workflow_call_and_tagged_dispatch_safely(self):
        text = (REPO_ROOT / ".github/workflows/docker.yml").read_text(encoding="utf-8")
        assert "workflow_call:" in text
        assert "workflow_dispatch:" in text
        assert "packages: write" in text
        # Never push unconditionally (also enforced by tools/check_ci_policy.py)
        assert not re.search(r"(?m)^\s*push:\s*true\s*$", text)
        # Never pass workflow_call.inputs.ref into checkout (CodeQL cache-poisoning guard)
        assert "inputs.ref" not in text
        # Fail closed if someone passes push=true on a non-tag ref
        assert "Reject push from non-tag ref" in text
        assert "!startsWith(github.ref, 'refs/tags/v')" in text
