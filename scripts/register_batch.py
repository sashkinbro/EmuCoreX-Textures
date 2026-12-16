#!/usr/bin/env python3
"""Register a verified local batch in textures.json and catalog-audit.json."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from prepare_pack import PackError, PackSummary, validate

MAX_GITHUB_ASSET_BYTES = 2 * 1024 * 1024 * 1024
TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
VARIANT_SEPARATOR = " \u2014 "


class RegistrationError(ValueError):
    pass


def external_download_url(value: object, repository: str) -> str | None:
    """Return an author-hosted download URL, or None for a mirrored asset.

    Author-hosted entries link the creator's own immutable archive (a tagged
    release asset or a codeload archive pinned to a full commit SHA) instead
    of a copy in this repository's releases.
    """
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise RegistrationError("externalDownloadUrl must be a non-empty HTTPS URL")
    url = value.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise RegistrationError(f"externalDownloadUrl must be a plain HTTPS URL: {url}")
    if f"/{repository.lower()}/" in parsed.path.lower():
        raise RegistrationError(
            "externalDownloadUrl must point at the author's host, not this repository"
        )
    host = parsed.netloc.lower()
    segments = [segment for segment in parsed.path.split("/") if segment]
    if host == "codeload.github.com":
        if len(segments) != 4 or segments[2] != "zip" or not re.fullmatch(
            r"[0-9a-f]{40}", segments[3]
        ):
            raise RegistrationError(
                "codeload URLs must be pinned to a full commit SHA: "
                "https://codeload.github.com/OWNER/REPO/zip/SHA"
            )
    elif host == "github.com":
        if len(segments) < 6 or segments[2:4] != ["releases", "download"] or segments[4] in (
            "latest",
            "nightly",
        ):
            raise RegistrationError(
                "GitHub URLs must name a tagged release asset, not a moving branch or tag"
            )
    if not unquote(segments[-1] if segments else ""):
        raise RegistrationError(f"externalDownloadUrl has no file name: {url}")
    return url


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8-sig") as stream:
        return json.load(stream)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def resolve_source_sha256(
    source_path: Path,
    expected_source_bytes: object,
    declared_source_sha256: object,
) -> str:
    if (
        not isinstance(expected_source_bytes, int)
        or isinstance(expected_source_bytes, bool)
        or expected_source_bytes <= 0
    ):
        raise RegistrationError("expectedSourceBytes must be a positive integer")
    declared = (
        declared_source_sha256.strip().upper()
        if isinstance(declared_source_sha256, str)
        else ""
    )
    if declared and (
        len(declared) != 64
        or any(character not in "0123456789ABCDEF" for character in declared)
    ):
        raise RegistrationError("sourceSha256 must be a 64-character hexadecimal digest")
    if source_path.is_file():
        if source_path.stat().st_size != expected_source_bytes:
            raise RegistrationError(f"source size mismatch: {source_path.name}")
        actual = sha256_file(source_path)
        if declared and actual != declared:
            raise RegistrationError(f"source SHA-256 mismatch: {source_path.name}")
        return actual
    if not declared:
        raise RegistrationError(
            f"source artifact is missing and sourceSha256 is absent: {source_path}"
        )
    return declared


def cached_summary(worker_log: Path, archive: Path) -> PackSummary | None:
    if not worker_log.is_file() or worker_log.stat().st_mtime < archive.stat().st_mtime:
        return None
    text = worker_log.read_text(encoding="utf-8-sig", errors="replace")
    decoder = json.JSONDecoder()
    summaries: list[dict[str, Any]] = []
    offset = 0
    while True:
        start = text.find("{", offset)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            offset = start + 1
            continue
        offset = end
        if isinstance(value, dict) and {
            "path",
            "sizeBytes",
            "sha256",
            "fileCount",
            "uncompressedBytes",
            "extensions",
            "manifestSha256",
            "contentSetSha256",
        } <= value.keys():
            summaries.append(value)
    for value in reversed(summaries):
        if (
            Path(str(value["path"])).name == archive.name
            and int(value["sizeBytes"]) == archive.stat().st_size
        ):
            return PackSummary(**value)
    return None


def pretty_json(
    value: Any,
    level: int = 0,
    compact_scalar_keys: frozenset[str] = frozenset(),
    current_key: str | None = None,
) -> str:
    padding = "  " * level
    child_padding = "  " * (level + 1)
    if isinstance(value, dict):
        if not value:
            return padding + "{}"
        lines = []
        for key, item in value.items():
            rendered = pretty_json(
                item, level + 1, compact_scalar_keys, current_key=key
            )
            lines.append(
                child_padding
                + json.dumps(key, ensure_ascii=False)
                + ": "
                + rendered[len(child_padding) :]
            )
        return padding + "{\n" + ",\n".join(lines) + "\n" + padding + "}"
    if isinstance(value, list):
        if not value:
            return padding + "[]"
        if current_key in compact_scalar_keys and all(
            not isinstance(item, (dict, list)) for item in value
        ):
            return padding + json.dumps(
                value, ensure_ascii=False, separators=(", ", ": ")
            )
        return (
            padding
            + "[\n"
            + ",\n".join(
                pretty_json(item, level + 1, compact_scalar_keys) for item in value
            )
            + "\n"
            + padding
            + "]"
        )
    return padding + json.dumps(value, ensure_ascii=False)


def write_json_atomic(
    path: Path,
    value: Any,
    *,
    compact_scalar_keys: frozenset[str] = frozenset(),
) -> None:
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=f"{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
        stream.write(pretty_json(value, compact_scalar_keys=compact_scalar_keys))
        stream.write("\n")
    os.replace(temporary, path)


def require_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RegistrationError(f"{label} must be non-empty text")
    return value.strip()


def provenance_keys(
    source_url: str,
    serials: Any,
    authors: Any,
) -> set[tuple[str, str, str]]:
    if not isinstance(serials, list) or not serials or not all(
        isinstance(serial, str) and serial.strip() for serial in serials
    ):
        raise RegistrationError("catalog.serials must be non-empty text entries")
    if not isinstance(authors, list) or not authors or not all(
        isinstance(author, str) and author.strip() for author in authors
    ):
        raise RegistrationError("catalog.authors must be non-empty text entries")
    normalized_url = source_url.strip().casefold()
    return {
        (normalized_url, serial.strip().upper(), author.strip().casefold())
        for serial in serials
        for author in authors
    }


def register(args: argparse.Namespace) -> tuple[dict[str, Any], dict[str, Any]]:
    if not TIMESTAMP_RE.fullmatch(str(args.verified_at)):
        raise RegistrationError(
            "--verified-at must be an ISO 8601 UTC timestamp such as 2026-01-01T00:00:00Z"
        )
    catalog = load_json(args.catalog)
    audit = load_json(args.audit)
    manifest = load_json(args.manifest)
    if not isinstance(manifest, list) or len(manifest) != args.expected_count:
        raise RegistrationError(
            f"manifest must contain exactly {args.expected_count} entries"
        )

    catalog_entries = catalog.get("entries")
    audit_batches = audit.get("batches")
    if not isinstance(catalog_entries, list) or not isinstance(audit_batches, list):
        raise RegistrationError("catalog or audit has an unsupported structure")

    existing_ids = {entry["id"] for entry in catalog_entries}
    existing_urls = {
        url
        for entry in catalog_entries
        for url in (
            [entry["downloadUrl"]]
            + [
                part["downloadUrl"]
                for part in entry.get("parts", [])
                if isinstance(part, dict) and "downloadUrl" in part
            ]
        )
    }
    existing_archive_hashes = {entry["sha256"].upper() for entry in catalog_entries}
    existing_provenance_keys: set[tuple[str, str, str]] = set()
    for entry in catalog_entries:
        existing_provenance_keys.update(
            provenance_keys(
                require_text(entry.get("sourceUrl"), "catalog.sourceUrl"),
                entry.get("serials"),
                entry.get("authors"),
            )
        )
    # Older catalog entries predate the audit ledger and may store an upstream
    # archive verbatim. Treat their published digest as a source digest too so
    # renaming and re-normalizing the same public artifact cannot bypass the
    # duplicate check.
    existing_source_hashes: set[str] = set(existing_archive_hashes)
    existing_manifest_hashes: set[str] = set()
    existing_content_hashes: set[str] = set()
    # Retired entries keep their fingerprints so the same archive or texture
    # set cannot quietly return under a new name.
    for record in audit.get("retired", []):
        existing_archive_hashes.add(str(record.get("sha256", "")).upper())
        existing_source_hashes.add(str(record.get("sha256", "")).upper())
        for field, target in (
            ("sourceSha256", existing_source_hashes),
            ("manifestSha256", existing_manifest_hashes),
            ("contentSetSha256", existing_content_hashes),
        ):
            if record.get(field):
                target.add(str(record[field]).upper())
        existing_urls.update(record.get("downloadUrls", []))
        existing_ids.add(str(record.get("catalogId", "")))
    for batch in audit_batches:
        if batch.get("id") == args.batch_id:
            raise RegistrationError(f"audit batch already exists: {args.batch_id}")
        for entry in batch.get("entries", []):
            existing_source_hashes.add(entry["sourceSha256"].upper())
            existing_manifest_hashes.add(entry["manifestSha256"].upper())
            existing_content_hashes.add(entry["contentSetSha256"].upper())
            if entry.get("derivativeSha256"):
                existing_archive_hashes.add(str(entry["derivativeSha256"]).upper())

    new_entries: list[dict[str, Any]] = []
    audit_entries: list[dict[str, Any]] = []
    for index, item in enumerate(manifest):
        label = f"manifest[{index}]"
        slug = require_text(item.get("slug"), f"{label}.slug")
        source_file = require_text(item.get("sourceFile"), f"{label}.sourceFile")
        asset_name = require_text(item.get("assetName"), f"{label}.assetName")
        asset_parts = item.get("assetParts", [])
        if not isinstance(asset_parts, list) or not all(
            isinstance(name, str) and name.strip() for name in asset_parts
        ):
            raise RegistrationError(f"{label}.assetParts must be an array of asset names")
        asset_parts = [name.strip() for name in asset_parts]
        if len(asset_parts) == 1:
            raise RegistrationError(f"{label}.assetParts must contain at least two parts")
        if len(asset_parts) != len(set(asset_parts)):
            raise RegistrationError(f"{label}.assetParts contains duplicates")
        catalog_fields = item.get("catalog")
        if not isinstance(catalog_fields, dict):
            raise RegistrationError(f"{label}.catalog must be an object")

        catalog_id = require_text(catalog_fields.get("id"), f"{label}.catalog.id")
        source_url = require_text(
            catalog_fields.get("sourceUrl"), f"{label}.catalog.sourceUrl"
        )
        candidate_provenance = provenance_keys(
            source_url,
            catalog_fields.get("serials"),
            catalog_fields.get("authors"),
        )
        provenance_overlap = candidate_provenance & existing_provenance_keys
        variant_evidence = item.get("sourceVariantEvidence")
        if provenance_overlap and not variant_evidence:
            raise RegistrationError(
                f"duplicate source/serial/author provenance: {catalog_id}; "
                "provide sourceVariantEvidence only for a verified distinct variant"
            )
        if variant_evidence is not None:
            if not isinstance(variant_evidence, list) or not variant_evidence:
                raise RegistrationError(
                    f"{label}.sourceVariantEvidence must be a non-empty array"
                )
        external_url = external_download_url(
            item.get("externalDownloadUrl"), args.repository
        )
        if external_url is not None and asset_parts:
            raise RegistrationError(f"{label}: author-hosted entries cannot be split into parts")
        source_path = args.source_dir / source_file
        archive_path = args.ready_dir / asset_name
        if not archive_path.is_file():
            raise RegistrationError(f"normalized asset is missing: {archive_path}")
        expected_source_bytes = item.get("expectedSourceBytes")
        source_sha256 = resolve_source_sha256(
            source_path,
            expected_source_bytes,
            item.get("sourceSha256"),
        )
        summary = None
        if args.validation_log_dir is not None:
            summary = cached_summary(
                args.validation_log_dir / f"{require_text(item.get('slug'), f'{label}.slug')}.out.log",
                archive_path,
            )
        summary = summary or validate(archive_path)
        physical_asset_names = asset_parts or [asset_name]
        physical_assets = [args.ready_dir / name for name in physical_asset_names]
        if external_url is not None:
            # The author's archive is what EmuCoreX downloads; the normalized
            # derivative only supplies the texture count and fingerprints.
            if not source_path.is_file():
                raise RegistrationError(
                    f"author-hosted entries need the downloaded source archive: {source_path}"
                )
            physical_assets = []
        for physical_asset in physical_assets:
            if not physical_asset.is_file():
                raise RegistrationError(f"release asset is missing: {physical_asset}")
            if physical_asset.stat().st_size >= MAX_GITHUB_ASSET_BYTES:
                raise RegistrationError(
                    f"release asset reaches GitHub's 2 GiB limit: {physical_asset.name}"
                )
        if asset_parts and sum(path.stat().st_size for path in physical_assets) != summary.sizeBytes:
            raise RegistrationError(f"multipart size does not reconstruct: {asset_name}")
        if external_url is not None:
            download_urls = [external_url]
            published_sha256 = source_sha256
            published_bytes = source_path.stat().st_size
            published_name = unquote(urlparse(external_url).path.rsplit("/", 1)[-1])
        else:
            download_urls = [
                f"https://github.com/{args.repository}/releases/download/"
                f"{args.release_tag}/{name}"
                for name in physical_asset_names
            ]
            published_sha256 = summary.sha256
            published_bytes = summary.sizeBytes
            published_name = asset_name
        download_url = download_urls[0]
        if catalog_id in existing_ids:
            raise RegistrationError(f"duplicate catalog id: {catalog_id}")
        duplicate_url = next((url for url in download_urls if url in existing_urls), None)
        if duplicate_url is not None:
            raise RegistrationError(f"duplicate download URL: {duplicate_url}")
        if summary.sha256 in existing_archive_hashes or published_sha256 in existing_archive_hashes:
            raise RegistrationError(f"duplicate normalized archive: {asset_name}")
        if source_sha256 in existing_source_hashes:
            raise RegistrationError(f"duplicate source archive: {source_file}")
        if summary.manifestSha256 in existing_manifest_hashes:
            raise RegistrationError(f"duplicate normalized manifest: {asset_name}")
        if summary.contentSetSha256 in existing_content_hashes:
            raise RegistrationError(f"duplicate texture content set: {asset_name}")

        variant = catalog_fields.get("variant")
        if variant is not None and (
            not isinstance(variant, str)
            or not variant.strip()
            or not str(catalog_fields["name"]).endswith(VARIANT_SEPARATOR + variant)
        ):
            raise RegistrationError(
                f"{label}.catalog.variant must be text that ends the pack name after ' \u2014 '"
            )
        entry = {
            "id": catalog_fields["id"],
            "name": catalog_fields["name"],
            **({"variant": variant} if variant is not None else {}),
            "gameTitle": catalog_fields["gameTitle"],
            "serials": catalog_fields["serials"],
            "version": catalog_fields["version"],
            "authors": catalog_fields["authors"],
            "credits": catalog_fields["credits"],
            "description": catalog_fields["description"],
            "downloadUrl": download_url,
            "sourceUrl": source_url,
            "license": catalog_fields["license"],
            "sizeBytes": published_bytes,
            "sha256": published_sha256,
            "fileCount": summary.fileCount,
            "previewUrls": catalog_fields.get("previewUrls", []),
        }
        if asset_parts:
            entry["parts"] = [
                {
                    "downloadUrl": url,
                    "sizeBytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                }
                for url, path in zip(download_urls, physical_assets)
            ]
        new_entries.append(entry)
        audit_entries.append(
            {
                "catalogId": catalog_id,
                "sourceArtifact": require_text(
                    item.get("sourceArtifact", source_file),
                    f"{label}.sourceArtifact",
                ),
                "sourceSha256": source_sha256,
                "assetName": published_name,
                **({"assetParts": asset_parts} if asset_parts else {}),
                "normalizedSha256": published_sha256,
                **(
                    {"hosting": "author", "derivativeSha256": summary.sha256}
                    if external_url is not None
                    else {}
                ),
                "manifestSha256": summary.manifestSha256,
                "contentSetSha256": summary.contentSetSha256,
                "comparedAgainst": item.get("comparedAgainst", []),
                **(
                    {"sourceVariantEvidence": variant_evidence}
                    if variant_evidence is not None
                    else {}
                ),
            }
        )
        existing_ids.add(catalog_id)
        existing_urls.update(download_urls)
        existing_archive_hashes.add(summary.sha256)
        existing_archive_hashes.add(published_sha256)
        existing_provenance_keys.update(candidate_provenance)
        existing_source_hashes.add(source_sha256)
        existing_manifest_hashes.add(summary.manifestSha256)
        existing_content_hashes.add(summary.contentSetSha256)

    catalog["generatedAt"] = args.verified_at
    catalog_entries.extend(new_entries)
    audit_batches.append(
        {
            "id": args.batch_id,
            "verifiedAt": args.verified_at,
            "releaseTag": args.release_tag,
            "entries": audit_entries,
        }
    )
    return catalog, audit


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--ready-dir", type=Path, required=True)
    parser.add_argument(
        "--validation-log-dir",
        type=Path,
        help="reuse worker validation summaries when the archive has not changed",
    )
    parser.add_argument("--catalog", type=Path, default=Path("textures.json"))
    parser.add_argument("--audit", type=Path, default=Path("catalog-audit.json"))
    parser.add_argument("--repository", default="sashkinbro/EmuCoreX-Textures")
    parser.add_argument("--release-tag", required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--verified-at", required=True)
    parser.add_argument("--expected-count", type=int, default=10)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    try:
        catalog, audit = register(args)
        if args.write:
            write_json_atomic(
                args.catalog,
                catalog,
                compact_scalar_keys=frozenset({"serials", "authors"}),
            )
            write_json_atomic(args.audit, audit)
        print(
            json.dumps(
                {
                    "entriesBefore": len(catalog["entries"]) - args.expected_count,
                    "entriesAfter": len(catalog["entries"]),
                    "batchId": args.batch_id,
                    "write": args.write,
                },
                indent=2,
            )
        )
        return 0
    except (RegistrationError, PackError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
