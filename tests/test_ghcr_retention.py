"""Protect bounded registry retention from deleting recent or untagged images."""

import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import prune_ghcr_images  # noqa: E402


class GhcrRetentionTests(unittest.TestCase):
    def test_prunes_only_old_sha_tagged_versions(self):
        versions = [
            {
                "id": idx,
                "created_at": f"2026-12-{idx:02d}T00:00:00Z",
                "metadata": {"container": {"tags": [f"{idx:040x}"]}},
            }
            for idx in range(1, 13)
        ]
        versions.append({"id": 99, "created_at": "2026-12-31T00:00:00Z", "metadata": {"container": {"tags": []}}})
        deleted = []

        removed = prune_ghcr_images.prune_versions(versions, 10, deleted.append)

        self.assertEqual(removed, [2, 1])
        self.assertEqual(deleted, [2, 1])

    def test_non_release_tags_are_never_deleted(self):
        versions = [
            {"id": 1, "created_at": "2026-01-01T00:00:00Z", "metadata": {"container": {"tags": ["latest"]}}},
            {"id": 2, "created_at": "2026-01-02T00:00:00Z", "metadata": {"container": {"tags": ["release", "a" * 40]}}},
        ]
        deleted = []
        prune_ghcr_images.prune_versions(versions, 1, deleted.append)
        self.assertEqual(deleted, [])

    def test_retention_limit_must_keep_at_least_one_release(self):
        with self.assertRaises(ValueError):
            prune_ghcr_images.prune_versions([], 0, lambda _version_id: None)


if __name__ == "__main__":
    unittest.main()
