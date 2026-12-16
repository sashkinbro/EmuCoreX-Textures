#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import validate_catalog


def entry(entry_id: str, *, url: str, digest: str) -> dict[str, object]:
    return {
        "id": entry_id,
        "name": entry_id,
        "gameTitle": "Test Game",
        "serials": ["SLUS-12345"],
        "version": "1",
        "authors": ["Test Author"],
        "downloadUrl": url,
        "sourceUrl": "https://example.com/source",
        "sizeBytes": 1,
        "sha256": digest,
        "fileCount": 1,
    }


class ValidateCatalogTest(unittest.TestCase):
    def run_catalog(
        self,
        entries: list[dict[str, object]],
        audit: dict[str, object] | None = None,
    ) -> str:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "textures.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "generatedAt": "2026-01-01T00:00:00Z",
                        "entries": entries,
                    }
                ),
                encoding="utf-8",
            )
            if audit is not None:
                (root / "catalog-audit.json").write_text(
                    json.dumps(audit),
                    encoding="utf-8",
                )
            with patch.object(validate_catalog, "ROOT", root):
                with self.assertRaises(SystemExit) as raised:
                    with contextlib.redirect_stdout(io.StringIO()):
                        validate_catalog.main()
            return str(raised.exception)

    def test_rejects_duplicate_archive_and_url(self) -> None:
        digest = "A" * 64
        url = "https://example.com/pack.zip"
        message = self.run_catalog(
            [
                entry("first", url=url, digest=digest),
                entry("second", url=url, digest=digest),
            ]
        )

        self.assertIn("duplicate downloadUrl", message)
        self.assertIn("duplicate archive sha256", message)

    def test_rejects_invalid_source_variant_evidence(self) -> None:
        digest = "A" * 64
        catalog_entry = entry(
            "variant-pack",
            url="https://example.com/variant-pack.zip",
            digest=digest,
        )
        audit = {
            "schemaVersion": 1,
            "batches": [
                {
                    "id": "test-batch",
                    "verifiedAt": "2026-01-01T00:00:00Z",
                    "entries": [
                        {
                            "catalogId": "variant-pack",
                            "sourceSha256": "B" * 64,
                            "assetName": "variant-pack.zip",
                            "normalizedSha256": digest,
                            "manifestSha256": "C" * 64,
                            "contentSetSha256": "D" * 64,
                            "comparedAgainst": [],
                            "sourceVariantEvidence": [
                                {
                                    "label": "alternate",
                                    "sourceUrl": "https://example.com/alternate.zip",
                                    "manifestSha256": "E" * 64,
                                    "contentSetSha256": "F" * 64,
                                    "relationToPublished": "unknown",
                                }
                            ],
                        }
                    ],
                }
            ],
        }

        message = self.run_catalog([catalog_entry], audit)

        self.assertIn("relationToPublished must be exact or different", message)

    def test_rejects_multipart_size_mismatch(self) -> None:
        catalog_entry = entry(
            "multipart-pack",
            url="https://example.com/pack.zip.part001",
            digest="A" * 64,
        )
        catalog_entry["sizeBytes"] = 3
        catalog_entry["parts"] = [
            {
                "downloadUrl": "https://example.com/pack.zip.part001",
                "sizeBytes": 1,
                "sha256": "B" * 64,
            },
            {
                "downloadUrl": "https://example.com/pack.zip.part002",
                "sizeBytes": 1,
                "sha256": "C" * 64,
            },
        ]

        message = self.run_catalog([catalog_entry])

        self.assertIn("parts sizes do not match sizeBytes", message)

    def test_accepts_variant_that_ends_the_name(self) -> None:
        first = entry("first", url="https://example.com/a.zip", digest="A" * 64)
        first["name"] = "Pack \u2014 DDS"
        first["variant"] = "DDS"
        second = entry("second", url="https://example.com/b.zip", digest="B" * 64)
        second["name"] = "Pack \u2014 PNG"
        second["variant"] = "PNG"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "textures.json").write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "generatedAt": "2026-01-01T00:00:00Z",
                        "entries": [first, second],
                    }
                ),
                encoding="utf-8",
            )
            output = io.StringIO()
            with patch.object(validate_catalog, "ROOT", root):
                with contextlib.redirect_stdout(output):
                    validate_catalog.main()
        self.assertIn("Catalog valid: 2 entries", output.getvalue())

    def test_codeload_archives_must_be_pinned_to_a_commit(self) -> None:
        self.assertTrue(
            validate_catalog.CODELOAD_ZIP_RE.fullmatch(
                "https://codeload.github.com/author/pack/zip/" + "0123456789" * 4
            )
        )
        for url in (
            "https://codeload.github.com/author/pack/zip/refs/heads/main",
            "https://codeload.github.com/author/pack/zip/main",
            "https://codeload.github.com/author/pack/tar.gz/" + "0123456789" * 4,
        ):
            with self.subTest(url=url):
                self.assertIsNone(validate_catalog.CODELOAD_ZIP_RE.fullmatch(url))

    def test_rejects_variant_missing_from_name_and_duplicate_names(self) -> None:
        first = entry("first", url="https://example.com/a.zip", digest="A" * 64)
        first["name"] = "Same Pack"
        first["variant"] = "DDS"
        second = entry("second", url="https://example.com/b.zip", digest="B" * 64)
        second["name"] = "same pack"

        message = self.run_catalog([first, second])

        self.assertIn("name must end with", message)
        self.assertIn("duplicate pack name", message)

    def test_rejects_unknown_fields_sentence_authors_and_bad_timestamps(self) -> None:
        catalog_entry = entry("pack", url="https://example.com/a.zip", digest="A" * 64)
        catalog_entry["authors"] = [
            "Texture pack credited to Someone by a list; original archive filename"
        ]
        catalog_entry["region"] = "PAL"
        catalog_entry["updatedAt"] = "09/12/2026 21:54:46"

        message = self.run_catalog([catalog_entry])

        self.assertIn("unknown fields: region", message)
        self.assertIn("authors must list names", message)
        self.assertIn("updatedAt must be an ISO 8601 date-time", message)

    def test_retired_ledger_must_be_consistent(self) -> None:
        kept = entry("kept", url="https://example.com/kept.zip", digest="A" * 64)
        audit = {
            "schemaVersion": 1,
            "batches": [],
            "retired": [
                {
                    "catalogId": "kept",
                    "retiredAt": "2026-01-01T00:00:00Z",
                    "duplicateOf": "missing",
                    "reason": "duplicate",
                    "sha256": "A" * 64,
                    "downloadUrls": ["http://example.com/old.zip"],
                }
            ],
        }

        message = self.run_catalog([kept], audit)

        self.assertIn("catalogId is still listed in textures.json", message)
        self.assertIn("duplicateOf must reference a listed catalog id", message)
        self.assertIn("downloadUrls must list HTTPS URLs", message)
        self.assertIn("republishes a retired archive", message)


if __name__ == "__main__":
    unittest.main()
