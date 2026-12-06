"""Unit tests for custom_components/masterbuilt/storage.py."""

import json
import stat
import tempfile
import unittest
from pathlib import Path

from _load import load

st = load("storage")


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def saved(self, cert_dir=None):
        cert_dir = cert_dir or self.root / "e1" / "certs"
        return cert_dir, st.save_cert(cert_dir, "CERT", "KEY", "cid", "arn:cert", "client123")


class CertTest(TempDirTest):
    def test_saved_key_and_folder_are_owner_only(self):
        cert_dir, cert = self.saved()
        self.assertEqual(mode(Path(cert["key_path"])), 0o600)
        self.assertEqual(mode(cert_dir), 0o700)
        self.assertEqual(cert["device_id"], "client123")
        self.assertEqual(cert["policies"], [])

    def test_world_readable_key_from_older_versions_is_tightened(self):
        cert_dir, cert = self.saved()
        Path(cert["key_path"]).chmod(0o644)
        st.load_cert(cert_dir)
        self.assertEqual(mode(Path(cert["key_path"])), 0o600)

    def test_any_missing_part_means_provision_again(self):
        for name in (st.KEY_FILE, st.CERT_FILE, st.META_FILE, st.DEVICE_ID_FILE):
            with self.subTest(missing=name):
                cert_dir, _ = self.saved(self.root / name / "certs")
                (cert_dir / name).unlink()
                self.assertIsNone(st.load_cert(cert_dir))

    def test_corrupt_metadata_or_blank_client_id_means_provision_again(self):
        cert_dir, _ = self.saved()
        (cert_dir / st.META_FILE).write_text("{not json")
        self.assertIsNone(st.load_cert(cert_dir))
        cert_dir, _ = self.saved(self.root / "e2" / "certs")
        (cert_dir / st.DEVICE_ID_FILE).write_text("  \n")
        self.assertIsNone(st.load_cert(cert_dir))


class PolicyTest(TempDirTest):
    def test_new_certificate_needs_every_policy(self):
        _, cert = self.saved()
        self.assertEqual(st.missing_policies(cert, ["a", "b"]), ["a", "b"])

    def test_recorded_policies_are_not_requested_again(self):
        cert_dir, cert = self.saved()
        cert = st.record_policies(cert_dir, cert, ["a"])
        self.assertEqual(st.missing_policies(cert, ["a", "b"]), ["b"])
        self.assertEqual(st.missing_policies(st.load_cert(cert_dir), ["a", "b"]), ["b"])

    def test_certificate_from_before_the_record_counts_as_attached(self):
        cert_dir, cert = self.saved()
        meta = json.loads((cert_dir / st.META_FILE).read_text())
        del meta["policies"]
        (cert_dir / st.META_FILE).write_text(json.dumps(meta))
        self.assertEqual(st.missing_policies(st.load_cert(cert_dir), ["a"]), [])


class MigrationTest(TempDirTest):
    def legacy(self):
        _, cert = self.saved(self.root / "certs")
        (self.root / st.DEVICE_CACHE).write_text(json.dumps({"cached_at": 1, "devices": []}))
        return cert

    def test_first_entry_takes_over_the_shared_files(self):
        self.legacy()
        entry = self.root / "entry1"
        self.assertTrue(st.migrate_legacy(self.root, entry))
        self.assertIsNotNone(st.load_cert(entry / "certs"))
        self.assertTrue((entry / st.DEVICE_CACHE).exists())
        self.assertFalse((self.root / "certs").exists())

    def test_second_entry_gets_nothing(self):
        self.legacy()
        st.migrate_legacy(self.root, self.root / "entry1")
        self.assertFalse(st.migrate_legacy(self.root, self.root / "entry2"))

    def test_existing_entry_folder_is_left_alone(self):
        self.legacy()
        (self.root / "entry1").mkdir()
        self.assertFalse(st.migrate_legacy(self.root, self.root / "entry1"))
        self.assertTrue((self.root / "certs").exists())


class DeviceCacheTest(TempDirTest):
    def test_fresh_stale_and_any_age(self):
        st.save_device_cache(self.root, [{"macAddress": "x"}], now=1000)
        self.assertEqual(st.load_device_cache(self.root, 100, now=1050), [{"macAddress": "x"}])
        self.assertIsNone(st.load_device_cache(self.root, 100, now=1200))
        self.assertIsNotNone(st.load_device_cache(self.root, None, now=10**9))

    def test_cache_holds_no_account_details(self):
        st.save_device_cache(self.root, [], now=1)
        self.assertEqual(set(json.loads((self.root / st.DEVICE_CACHE).read_text())), {"cached_at", "devices"})

    def test_corrupt_cache_is_ignored(self):
        (self.root / st.DEVICE_CACHE).write_text("[]")
        self.assertIsNone(st.load_device_cache(self.root, None))


if __name__ == "__main__":
    unittest.main()
