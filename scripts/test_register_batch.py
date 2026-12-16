import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from register_batch import (
    RegistrationError,
    external_download_url,
    provenance_keys,
    resolve_source_sha256,
    sha256_file,
)


class ProvenanceKeyTests(unittest.TestCase):
    def test_normalizes_url_serial_and_author_case(self):
        left = provenance_keys(
            "HTTPS://EXAMPLE.COM/PACK",
            ["slus-20062"],
            ["FunnyNameXYZ"],
        )
        right = provenance_keys(
            "https://example.com/pack",
            ["SLUS-20062"],
            ["funnynamexyz"],
        )
        self.assertEqual(left, right)

    def test_different_author_or_serial_does_not_overlap(self):
        original = provenance_keys(
            "https://example.com/thread",
            ["SLUS-20062"],
            ["Author A"],
        )
        other_author = provenance_keys(
            "https://example.com/thread",
            ["SLUS-20062"],
            ["Author B"],
        )
        other_serial = provenance_keys(
            "https://example.com/thread",
            ["SLUS-21590"],
            ["Author A"],
        )
        self.assertFalse(original & other_author)
        self.assertFalse(original & other_serial)

    def test_rejects_invalid_serial_list(self):
        with self.assertRaises(RegistrationError):
            provenance_keys("https://example.com/thread", [], ["Author"])


class SourceEvidenceTests(unittest.TestCase):
    def test_uses_verified_digest_when_streamed_source_was_removed(self):
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "streamed-source.7z"
            digest = "A" * 64
            self.assertEqual(resolve_source_sha256(missing, 123, digest), digest)

    def test_checks_declared_digest_when_source_is_present(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "source.zip"
            source.write_bytes(b"verified source")
            digest = sha256_file(source)
            self.assertEqual(
                resolve_source_sha256(source, source.stat().st_size, digest),
                digest,
            )
            with self.assertRaises(RegistrationError):
                resolve_source_sha256(source, source.stat().st_size, "0" * 64)

    def test_missing_source_requires_a_valid_digest(self):
        with TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.zip"
            with self.assertRaises(RegistrationError):
                resolve_source_sha256(missing, 123, None)
            with self.assertRaises(RegistrationError):
                resolve_source_sha256(missing, 123, "not-a-digest")


class ExternalDownloadUrlTests(unittest.TestCase):
    REPOSITORY = "sashkinbro/EmuCoreX-Textures"

    def test_mirrored_entries_have_no_external_url(self):
        self.assertIsNone(external_download_url(None, self.REPOSITORY))

    def test_accepts_tagged_release_assets_and_pinned_codeload_archives(self):
        release = "https://github.com/author/pack/releases/download/v1.0/Pack.zip"
        codeload = "https://codeload.github.com/author/pack/zip/" + "a" * 40
        self.assertEqual(external_download_url(release, self.REPOSITORY), release)
        self.assertEqual(external_download_url(codeload, self.REPOSITORY), codeload)

    def test_rejects_moving_or_unsafe_urls(self):
        for url in (
            "http://github.com/author/pack/releases/download/v1.0/Pack.zip",
            "https://github.com/author/pack/releases/download/latest/Pack.zip",
            "https://github.com/author/pack/archive/refs/heads/main.zip",
            "https://codeload.github.com/author/pack/zip/refs/heads/main",
            "https://example.com/pack.zip?token=secret",
            "https://github.com/sashkinbro/EmuCoreX-Textures/releases/download/t/Pack.zip",
            "",
        ):
            with self.subTest(url=url), self.assertRaises(RegistrationError):
                external_download_url(url, self.REPOSITORY)


if __name__ == "__main__":
    unittest.main()
