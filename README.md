# EmuCoreX Texture Catalog

Curated texture-pack catalog consumed by the EmuCoreX texture manager.

The Git history contains metadata only. Texture archives are hosted as assets
in this repository's Releases, with original creators and source pages credited
in the catalog. Git LFS must not be used.

## Files

- `textures.json` - production catalog used by EmuCoreX.
- `catalog-audit.json` - persistent source and content fingerprints for
  published batches and duplicate prevention.
- `schemas/texture-catalog.schema.json` - public format contract.
- `scripts/validate_catalog.py` - dependency-free validation.
- `scripts/prepare_pack.py` - safe normalization, inspection and comparison.
- `scripts/split_pack.py` - deterministic binary splitting for normalized ZIPs
  that exceed GitHub's per-asset limit.
- `scripts/safe_extract_7z.py` - guarded integrity testing and extraction of
  public 7z sources.
- `scripts/register_batch.py` - atomic configurable-size catalog and audit
  registration.

Every pack keeps its original author, credits, source link, immutable download
URL or multipart URLs, archive size, SHA-256 digest, and supported game serials.

The current catalog contains **725 verified texture packs** covering **640
regional game serials** and **3,017,840 replacement texture files**. These
totals come from the published `textures.json` catalog. Archives are inspected
before publication; source-only projects, screenshots and emulator-incompatible
dumps are not listed as downloadable packs. Multipart archives count as one
pack in the catalog but as multiple assets in a GitHub release. Distinct
same-game variants are listed only after source and content comparison.

When a game has more than one pack, each carries a `variant` label (author,
version, format, edition or coverage) that also ends its name.

The December 2026 review compared every archive's textures (name, size and
CRC-32) across the catalog and retired 48 entries: 34 byte-identical copies of
another listed pack, 13 superseded or near-identical re-packs, and one archive
in GameCube texture format. They are kept with their fingerprints in the
`retired` ledger of `catalog-audit.json`, so the same content cannot be added
again.

Batch 020 adds 4 author-hosted packs (Shinobi v2, Grand Theft Auto: Vice City
Stories BC7 v0.1, Ben 10: Alien Force v0.3 and Chicken Little; 2.10 GB). Their
download URLs are the authors' own tagged GitHub release assets or a
repository archive pinned to a commit, verified against exact sizes and
SHA-256 digests.

See [CONTRIBUTING.md](CONTRIBUTING.md) before adding a pack.
