#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
SERIAL_RE = re.compile(r"^[A-Z]{4}-\d{5}$")
HASH_RE = re.compile(r"^[0-9A-Fa-f]{64}$")
MAX_CATALOG_BYTES = 8 * 1024 * 1024
MAX_TEXTURE_ARCHIVE_BYTES = 16 * 1024 * 1024 * 1024
MAX_TEXTURE_PART_BYTES = 2 * 1024 * 1024 * 1024
MAX_TEXTURE_FILE_COUNT = 50_000
MAX_VARIANT_LENGTH = 40
MAX_AUTHOR_LENGTH = 64
VARIANT_SEPARATOR = " \u2014 "
# GitHub repository archives pinned to a full commit SHA (immutable; EmuCoreX
# strips the REPO-SHA/ root folder).
CODELOAD_ZIP_RE = re.compile(r"https://codeload\.github\.com/[^/]+/[^/]+/zip/[0-9a-f]{40}")
TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"
)
ENTRY_FIELDS = {
    "id",
    "name",
    "variant",
    "gameTitle",
    "serials",
    "version",
    "authors",
    "credits",
    "description",
    "downloadUrl",
    "sourceUrl",
    "license",
    "sizeBytes",
    "sha256",
    "fileCount",
    "previewUrls",
    "parts",
    "updatedAt",
    "correctionHistory",
}


def valid_https(value: object) -> bool:
    parsed = urlparse(str(value))
    return parsed.scheme == "https" and bool(parsed.netloc)


def valid_timestamp(value: object) -> bool:
    return isinstance(value, str) and bool(TIMESTAMP_RE.fullmatch(value))


def non_empty_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def main() -> None:
    catalog_path = ROOT / "textures.json"
    if catalog_path.stat().st_size > MAX_CATALOG_BYTES:
        raise SystemExit("textures.json exceeds the application's 8 MiB catalog limit")
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if data.get("schemaVersion") != 1:
        errors.append("schemaVersion must be 1")
    if not valid_timestamp(data.get("generatedAt")):
        errors.append("generatedAt must be an ISO 8601 date-time such as 2026-01-01T00:00:00Z")
    entries = data.get("entries")
    if not isinstance(entries, list):
        errors.append("entries must be an array")
        entries = []
    ids: set[str] = set()
    download_urls: dict[str, str] = {}
    archive_hashes: dict[str, str] = {}
    catalog_by_id: dict[str, dict[str, object]] = {}
    names: dict[str, str] = {}
    for index, entry in enumerate(entries):
        label = f"entries[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{label} must be an object")
            continue
        history = entry.get("correctionHistory", [])
        if not isinstance(history, list) or not all(
            isinstance(item, dict)
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(item.get("date", "")))
            and non_empty_text(item.get("reason"))
            and set(item) <= {"date", "reason", "previousDownloadUrl", "previousSha256"}
            and (
                "previousSha256" not in item
                or HASH_RE.fullmatch(str(item["previousSha256"]).upper())
            )
            for item in history
        ):
            errors.append(
                f"{label}.correctionHistory must list objects with a date, a reason and "
                "optional previousDownloadUrl/previousSha256"
            )
        unknown = sorted(set(entry) - ENTRY_FIELDS)
        if unknown:
            errors.append(f"{label} has unknown fields: {', '.join(unknown)}")
        for field in ("name", "gameTitle", "version"):
            if not non_empty_text(entry.get(field)):
                errors.append(f"{label}.{field} must be non-empty text")
        name = str(entry.get("name", ""))
        name_key = name.strip().casefold()
        if name_key in names:
            errors.append(
                f"duplicate pack name: {name!r} ({names[name_key]} and {entry.get('id')}); "
                "add a variant label that tells the packs apart"
            )
        elif name_key:
            names[name_key] = str(entry.get("id"))
        if "variant" in entry:
            variant = entry["variant"]
            if (
                not non_empty_text(variant)
                or variant != variant.strip()
                or len(variant) > MAX_VARIANT_LENGTH
            ):
                errors.append(
                    f"{label}.variant must be trimmed text of at most {MAX_VARIANT_LENGTH} characters"
                )
            elif not name.endswith(VARIANT_SEPARATOR + variant) or len(name) == len(
                VARIANT_SEPARATOR + variant
            ):
                errors.append(
                    f"{label}.name must end with ' \u2014 {variant}' so applications that "
                    "ignore variant still show it"
                )
        if "updatedAt" in entry and not valid_timestamp(entry.get("updatedAt")):
            errors.append(f"{label}.updatedAt must be an ISO 8601 date-time")
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id.strip():
            errors.append(f"{label}.id is required")
        elif entry_id in ids:
            errors.append(f"duplicate id: {entry_id}")
        ids.add(str(entry_id))
        if isinstance(entry_id, str):
            catalog_by_id[entry_id] = entry
        serials = entry.get("serials", [])
        if not serials or any(not SERIAL_RE.fullmatch(str(value)) for value in serials):
            errors.append(f"{label}.serials must contain valid serials")
        elif len(serials) != len(set(serials)):
            errors.append(f"{label}.serials contains duplicates")
        for field in ("downloadUrl", "sourceUrl"):
            if not valid_https(entry.get(field)):
                errors.append(f"{label}.{field} must be an HTTPS URL")
        download_url = str(entry.get("downloadUrl", ""))
        parts = entry.get("parts", [])
        if not isinstance(parts, list):
            errors.append(f"{label}.parts must be an array")
            parts = []
        if parts and len(parts) < 2:
            errors.append(f"{label}.parts must contain at least two parts")
        if not parts and not (
            download_url.lower().endswith(".zip") or CODELOAD_ZIP_RE.fullmatch(download_url)
        ):
            errors.append(f"{label}.downloadUrl must point to a ZIP archive")
        part_size_total = 0
        part_urls: set[str] = set()
        for part_index, part in enumerate(parts):
            part_label = f"{label}.parts[{part_index}]"
            if not isinstance(part, dict):
                errors.append(f"{part_label} must be an object")
                continue
            part_url = str(part.get("downloadUrl", ""))
            if not valid_https(part_url):
                errors.append(f"{part_label}.downloadUrl must be an HTTPS URL")
            if part_url.casefold() in part_urls:
                errors.append(f"{label}.parts contains duplicate URLs")
            part_urls.add(part_url.casefold())
            part_size = part.get("sizeBytes")
            if not isinstance(part_size, int) or part_size < 1 or part_size >= MAX_TEXTURE_PART_BYTES:
                errors.append(f"{part_label}.sizeBytes must be below 2 GiB")
            else:
                part_size_total += part_size
            if not HASH_RE.fullmatch(str(part.get("sha256", ""))):
                errors.append(f"{part_label}.sha256 must be a SHA-256 digest")
        first_part_url = (
            str(parts[0].get("downloadUrl", ""))
            if parts and isinstance(parts[0], dict)
            else ""
        )
        if parts and download_url != first_part_url:
            errors.append(f"{label}.downloadUrl must match the first multipart URL")
        if parts and isinstance(entry.get("sizeBytes"), int) and part_size_total != entry["sizeBytes"]:
            errors.append(f"{label}.parts sizes do not match sizeBytes")
        download_key = download_url.casefold()
        if download_key in download_urls:
            errors.append(
                f"duplicate downloadUrl: {download_url} "
                f"({download_urls[download_key]} and {entry_id})"
            )
        elif download_url:
            download_urls[download_key] = str(entry_id)
        archive_hash = str(entry.get("sha256", ""))
        if not HASH_RE.fullmatch(archive_hash):
            errors.append(f"{label}.sha256 must be a SHA-256 digest")
        else:
            hash_key = archive_hash.upper()
            if hash_key in archive_hashes:
                errors.append(
                    f"duplicate archive sha256: {archive_hash} "
                    f"({archive_hashes[hash_key]} and {entry_id})"
                )
            else:
                archive_hashes[hash_key] = str(entry_id)
        for field in ("sizeBytes", "fileCount"):
            if not isinstance(entry.get(field), int) or entry[field] < 1:
                errors.append(f"{label}.{field} must be positive")
        if isinstance(entry.get("sizeBytes"), int) and entry["sizeBytes"] > MAX_TEXTURE_ARCHIVE_BYTES:
            errors.append(f"{label}.sizeBytes exceeds the application's 16 GiB limit")
        if isinstance(entry.get("fileCount"), int) and entry["fileCount"] > MAX_TEXTURE_FILE_COUNT:
            errors.append(f"{label}.fileCount exceeds the application's 50,000-file limit")
        authors = entry.get("authors")
        if not isinstance(authors, list) or not authors:
            errors.append(f"{label}.authors must not be empty")
        else:
            for author in authors:
                if (
                    not non_empty_text(author)
                    or author != author.strip()
                    or len(author) > MAX_AUTHOR_LENGTH
                    or ";" in author
                ):
                    errors.append(
                        f"{label}.authors must list names (trimmed, at most "
                        f"{MAX_AUTHOR_LENGTH} characters, no sentences): {author!r}"
                    )
        if len(set(map(str, authors or []))) != len(authors or []):
            errors.append(f"{label}.authors contains duplicates")
        for preview in entry.get("previewUrls", []):
            if not valid_https(preview):
                errors.append(f"{label}.previewUrls contains an invalid URL")

    audit_path = ROOT / "catalog-audit.json"
    if audit_path.exists():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        if audit.get("schemaVersion") != 1:
            errors.append("catalog-audit.json schemaVersion must be 1")
        batches = audit.get("batches")
        if not isinstance(batches, list):
            errors.append("catalog-audit.json batches must be an array")
            batches = []
        audit_ids: set[str] = set()
        audit_normalized_hashes: set[str] = set()
        audit_manifest_hashes: set[str] = set()
        audit_content_hashes: set[str] = set()
        retired = audit.get("retired", [])
        if not isinstance(retired, list):
            errors.append("catalog-audit.json retired must be an array")
            retired = []
        retired_ids: set[str] = set()
        retired_archive_hashes: set[str] = set()
        for retired_index, record in enumerate(retired):
            retired_label = f"catalog-audit.retired[{retired_index}]"
            if not isinstance(record, dict):
                errors.append(f"{retired_label} must be an object")
                continue
            retired_id = record.get("catalogId")
            if not non_empty_text(retired_id):
                errors.append(f"{retired_label}.catalogId must be non-empty text")
                continue
            if retired_id in catalog_by_id:
                errors.append(f"{retired_label}.catalogId is still listed in textures.json")
            if retired_id in retired_ids:
                errors.append(f"duplicate retired catalogId: {retired_id}")
            retired_ids.add(str(retired_id))
            if "duplicateOf" in record and record.get("duplicateOf") not in catalog_by_id:
                errors.append(f"{retired_label}.duplicateOf must reference a listed catalog id")
            if not non_empty_text(record.get("reason")):
                errors.append(f"{retired_label}.reason must be non-empty text")
            if not valid_timestamp(record.get("retiredAt")):
                errors.append(f"{retired_label}.retiredAt must be an ISO 8601 date-time")
            urls = record.get("downloadUrls")
            if not isinstance(urls, list) or not urls or not all(map(valid_https, urls)):
                errors.append(f"{retired_label}.downloadUrls must list HTTPS URLs")
            archive_hash = str(record.get("sha256", "")).upper()
            if not HASH_RE.fullmatch(archive_hash):
                errors.append(f"{retired_label}.sha256 must be a SHA-256 digest")
            else:
                retired_archive_hashes.add(archive_hash)
            for field, seen_hashes in (
                ("sourceSha256", None),
                ("manifestSha256", audit_manifest_hashes),
                ("contentSetSha256", audit_content_hashes),
            ):
                if field not in record:
                    continue
                value = str(record[field]).upper()
                if not HASH_RE.fullmatch(value):
                    errors.append(f"{retired_label}.{field} must be a SHA-256 digest")
                elif seen_hashes is not None:
                    if value in seen_hashes:
                        errors.append(f"duplicate retired {field}: {value}")
                    seen_hashes.add(value)
        for entry_id, catalog_entry in catalog_by_id.items():
            if str(catalog_entry.get("sha256", "")).upper() in retired_archive_hashes:
                errors.append(f"{entry_id} republishes a retired archive")
        for batch_index, batch in enumerate(batches):
            batch_label = f"catalog-audit.batches[{batch_index}]"
            verified_at = batch.get("verifiedAt")
            if not valid_timestamp(verified_at) and not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}", str(verified_at)
            ):
                errors.append(f"{batch_label}.verifiedAt must be an ISO 8601 date or date-time")
            audit_entries = batch.get("entries", [])
            if not isinstance(audit_entries, list) or not audit_entries:
                errors.append(f"{batch_label}.entries must be a non-empty array")
                continue
            for audit_index, audit_entry in enumerate(audit_entries):
                audit_label = f"{batch_label}.entries[{audit_index}]"
                catalog_id = str(audit_entry.get("catalogId", ""))
                catalog_entry = catalog_by_id.get(catalog_id)
                if catalog_entry is None:
                    errors.append(f"{audit_label}.catalogId is missing from textures.json")
                    continue
                if catalog_id in audit_ids:
                    errors.append(f"duplicate audit catalogId: {catalog_id}")
                audit_ids.add(catalog_id)

                hash_fields = (
                    ("sourceSha256", None),
                    ("normalizedSha256", audit_normalized_hashes),
                    ("manifestSha256", audit_manifest_hashes),
                    ("contentSetSha256", audit_content_hashes),
                )
                for field, seen_hashes in hash_fields:
                    value = str(audit_entry.get(field, "")).upper()
                    if not HASH_RE.fullmatch(value):
                        errors.append(f"{audit_label}.{field} must be a SHA-256 digest")
                    elif seen_hashes is not None:
                        if value in seen_hashes:
                            errors.append(f"duplicate audit {field}: {value}")
                        seen_hashes.add(value)

                normalized_hash = str(audit_entry.get("normalizedSha256", "")).upper()
                if normalized_hash != str(catalog_entry.get("sha256", "")).upper():
                    errors.append(f"{audit_label}.normalizedSha256 does not match textures.json")
                catalog_parts = catalog_entry.get("parts", [])
                if catalog_parts:
                    expected_parts = [
                        unquote(urlparse(str(part.get("downloadUrl", ""))).path.rsplit("/", 1)[-1])
                        for part in catalog_parts
                    ]
                    if audit_entry.get("assetParts") != expected_parts:
                        errors.append(f"{audit_label}.assetParts do not match parts URLs")
                else:
                    expected_asset = unquote(
                        urlparse(str(catalog_entry.get("downloadUrl", ""))).path.rsplit("/", 1)[-1]
                    )
                    if audit_entry.get("assetName") != expected_asset:
                        errors.append(f"{audit_label}.assetName does not match downloadUrl")
                hosting = audit_entry.get("hosting")
                if hosting is not None:
                    if hosting != "author":
                        errors.append(f"{audit_label}.hosting must be \"author\" when present")
                    if not HASH_RE.fullmatch(str(audit_entry.get("derivativeSha256", "")).upper()):
                        errors.append(
                            f"{audit_label}.derivativeSha256 must be the normalized check archive digest"
                        )
                    if "/sashkinbro/emucorex-textures/" in str(catalog_entry.get("downloadUrl", "")).lower():
                        errors.append(f"{audit_label} is author-hosted but links this repository")
                    if catalog_entry.get("parts"):
                        errors.append(f"{audit_label} is author-hosted but has parts")
                for compared_id in audit_entry.get("comparedAgainst", []):
                    if compared_id not in catalog_by_id and compared_id not in retired_ids:
                        errors.append(
                            f"{audit_label}.comparedAgainst references unknown id: "
                            f"{compared_id}"
                        )
                variant_evidence = audit_entry.get("sourceVariantEvidence", [])
                if not isinstance(variant_evidence, list):
                    errors.append(f"{audit_label}.sourceVariantEvidence must be an array")
                    continue
                for evidence_index, evidence in enumerate(variant_evidence):
                    evidence_label = (
                        f"{audit_label}.sourceVariantEvidence[{evidence_index}]"
                    )
                    if not isinstance(evidence, dict):
                        errors.append(f"{evidence_label} must be an object")
                        continue
                    if not str(evidence.get("label", "")).strip():
                        errors.append(f"{evidence_label}.label must be non-empty text")
                    if not valid_https(evidence.get("sourceUrl")):
                        errors.append(f"{evidence_label}.sourceUrl must be an HTTPS URL")
                    for field in ("manifestSha256", "contentSetSha256"):
                        value = str(evidence.get(field, "")).upper()
                        if not HASH_RE.fullmatch(value):
                            errors.append(f"{evidence_label}.{field} must be a SHA-256 digest")
                    if evidence.get("relationToPublished") not in {"exact", "different"}:
                        errors.append(
                            f"{evidence_label}.relationToPublished must be exact or different"
                        )
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Catalog valid: {len(entries)} entries")


if __name__ == "__main__":
    main()
