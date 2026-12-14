"""Synthetic tests for the M3 IA-09 projection reference rules."""
from __future__ import annotations

import unittest

from edzbot.catalog_projection import (
    ArtifactProductLink,
    CatalogProjectionError,
    EligibleArtifactVersion,
    partition_records,
    project_availability,
    project_relations,
)


class CatalogProjectionTests(unittest.TestCase):
    def setUp(self):
        self.eligible = [
            EligibleArtifactVersion("artifact-1", "publication-1", "version-1")
        ]
        # Mimic v_catalog_searchable: eligibility is anchored by PRIMARY only.
        self.links = [
            ArtifactProductLink("artifact-1", "product-related-b", "RELATED"),
            ArtifactProductLink("artifact-1", "product-primary", "PRIMARY"),
            ArtifactProductLink("artifact-1", "product-related-a", "RELATED"),
        ]

    def test_expands_primary_and_related_using_version_scoped_downloadability(self):
        rows = project_relations(
            self.eligible,
            self.links,
            quarantined_product_ids={"product-related-b"},
            downloadable_version_ids={"version-1"},
        )
        self.assertEqual(
            [row.record_id for row in rows],
            [
                "version-1:product-primary",
                "version-1:product-related-a",
                "version-1:product-related-b",
            ],
        )
        by_product = {row.product_id: row for row in rows}
        self.assertEqual(by_product["product-primary"].relation_type, "PRIMARY")
        self.assertTrue(by_product["product-primary"].download_capable)
        self.assertTrue(by_product["product-related-a"].download_capable)
        self.assertFalse(by_product["product-related-b"].download_capable)
        self.assertTrue(by_product["product-related-b"].is_conflict_hidden)

    def test_related_rows_are_not_downloadable_without_downloadable_version(self):
        rows = project_relations(self.eligible, self.links)
        self.assertTrue(all(not row.download_capable for row in rows))

    def test_order_is_deterministic_independent_of_link_input_order(self):
        forward = project_relations(self.eligible, self.links)
        reverse = project_relations(self.eligible, list(reversed(self.links)))
        self.assertEqual(forward, reverse)

    def test_duplicate_primary_related_product_identity_fails_closed(self):
        links = self.links + [
            ArtifactProductLink("artifact-1", "product-primary", "RELATED")
        ]
        with self.assertRaises(CatalogProjectionError) as caught:
            project_relations(self.eligible, links)
        self.assertEqual(caught.exception.code, "DUPLICATE_RECORD_ID")

    def test_multiple_primary_links_fail_closed(self):
        links = self.links + [
            ArtifactProductLink("artifact-1", "second-primary", "PRIMARY")
        ]
        with self.assertRaises(CatalogProjectionError) as caught:
            project_relations(self.eligible, links)
        self.assertEqual(caught.exception.code, "PRIMARY_RELATION_CARDINALITY_INVALID")

    def test_quarantined_primary_is_rejected_even_if_anchor_claims_eligible(self):
        with self.assertRaises(CatalogProjectionError) as caught:
            project_relations(
                self.eligible,
                self.links,
                quarantined_product_ids={"product-primary"},
            )
        self.assertEqual(caught.exception.code, "PRIMARY_PRODUCT_QUARANTINED")

    def test_version_id_cannot_be_reused_for_a_different_artifact(self):
        eligible = self.eligible + [
            EligibleArtifactVersion("artifact-2", "publication-2", "version-1")
        ]
        with self.assertRaises(CatalogProjectionError) as caught:
            project_relations(eligible, self.links)
        self.assertEqual(caught.exception.code, "DUPLICATE_VERSION_ID")

    def test_c8_availability_mapping(self):
        cases = [
            ("AVAILABLE", True, False, False, "AVAILABLE"),
            ("UPLOAD_PENDING", False, False, False, "PENDING_CACHE"),
            ("UPLOADING", False, False, False, "PENDING_CACHE"),
            ("VERIFYING", False, False, False, "PENDING_CACHE"),
            ("ABSENT", False, True, False, "PENDING_CACHE"),
            ("ABSENT", False, False, False, "UNAVAILABLE"),
            ("DELETE_PENDING", False, True, True, "PENDING_CACHE"),
            ("DELETE_PENDING", False, True, False, "UNAVAILABLE"),
            ("DELETE_PENDING", False, False, True, "UNAVAILABLE"),
            ("VERIFY_FAILED", False, True, True, "UNAVAILABLE"),
            ("UNKNOWN_STATE", False, True, True, "UNAVAILABLE"),
        ]
        for state, downloadable, source, queued, expected in cases:
            with self.subTest(state=state, source=source, queued=queued):
                self.assertEqual(
                    project_availability(
                        state,
                        version_downloadable=downloadable,
                        recoverable_source_available=source,
                        refill_job_queued=queued,
                    ),
                    expected,
                )

    def test_shard_partition_is_sorted_contiguous_and_uses_caller_cap(self):
        rows = project_relations(self.eligible, self.links)
        shards = partition_records(rows, max_rows=2)
        self.assertEqual([s.shard_number for s in shards], [0, 1])
        self.assertEqual([len(s.rows) for s in shards], [2, 1])
        self.assertEqual(shards[0].min_record_id, "version-1:product-primary")
        self.assertEqual(shards[0].max_record_id, "version-1:product-related-a")
        self.assertEqual(shards[1].min_record_id, "version-1:product-related-b")
        self.assertLess(shards[0].max_record_id, shards[1].min_record_id)

    def test_partition_rejects_duplicate_record_ids(self):
        rows = project_relations(self.eligible, self.links)
        with self.assertRaises(CatalogProjectionError) as caught:
            partition_records(rows + rows[:1], max_rows=2)
        self.assertEqual(caught.exception.code, "DUPLICATE_RECORD_ID")

    def test_record_id_components_must_not_contain_delimiter(self):
        eligible = [
            EligibleArtifactVersion("artifact-1", "publication-1", "version:bad")
        ]
        with self.assertRaises(CatalogProjectionError) as caught:
            project_relations(eligible, self.links)
        self.assertEqual(caught.exception.code, "INVALID_PROJECTION_ID_COMPONENT")


if __name__ == "__main__":
    unittest.main()
