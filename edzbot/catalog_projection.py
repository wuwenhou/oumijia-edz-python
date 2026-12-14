"""Local reference projection rules for M3 IA-09.

Detached from SQLite/D1, Workers, R2 and customer routes. Implements only the
eligibility-anchor expansion, relation privacy flag, version-level download
capability, C8 availability mapping and deterministic row-count partition
primitive for synthetic conformance tests.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


class CatalogProjectionError(ValueError):
    """Fail-closed error from the local IA-09 reference materializer."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class EligibleArtifactVersion:
    catalog_artifact_id: str
    publication_id: str
    version_id: str


@dataclass(frozen=True)
class ArtifactProductLink:
    catalog_artifact_id: str
    product_id: str
    relation_type: str


@dataclass(frozen=True)
class ProjectedRelation:
    record_id: str
    catalog_artifact_id: str
    publication_id: str
    version_id: str
    product_id: str
    relation_type: str
    is_conflict_hidden: bool
    download_capable: bool


@dataclass(frozen=True)
class RecordShard:
    shard_number: int
    rows: tuple[ProjectedRelation, ...]
    min_record_id: str
    max_record_id: str


def _required_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or ":" in value:
        raise CatalogProjectionError(
            "INVALID_PROJECTION_ID_COMPONENT",
            field + " must be a non-empty opaque ID without the record_id delimiter.",
        )
    return value


def project_relations(
    eligible_versions: Iterable[EligibleArtifactVersion],
    product_links: Iterable[ArtifactProductLink],
    *,
    quarantined_product_ids: set[str] | frozenset[str] = frozenset(),
    downloadable_version_ids: set[str] | frozenset[str] = frozenset(),
) -> list[ProjectedRelation]:
    """Expand v_catalog_searchable artifact/version anchors into product links.

    downloadable_version_ids is version-scoped. D1's v_catalog_downloadable
    view contains PRIMARY product rows only, so matching a RELATED row by
    (version_id, product_id) would incorrectly mark all RELATED rows unavailable.
    """
    eligible_by_artifact: dict[str, EligibleArtifactVersion] = {}
    version_to_artifact: dict[str, str] = {}

    for eligible in eligible_versions:
        artifact_id = _required_id(eligible.catalog_artifact_id, "catalog_artifact_id")
        publication_id = _required_id(eligible.publication_id, "publication_id")
        version_id = _required_id(eligible.version_id, "version_id")
        prior = eligible_by_artifact.get(artifact_id)
        candidate = EligibleArtifactVersion(artifact_id, publication_id, version_id)
        if prior is not None and prior != candidate:
            raise CatalogProjectionError(
                "AMBIGUOUS_ELIGIBLE_ARTIFACT",
                "One artifact resolved to more than one eligible publication/version.",
            )
        other_artifact = version_to_artifact.get(version_id)
        if other_artifact is not None and other_artifact != artifact_id:
            raise CatalogProjectionError(
                "DUPLICATE_VERSION_ID",
                "A version_id cannot belong to multiple artifacts.",
            )
        eligible_by_artifact[artifact_id] = candidate
        version_to_artifact[version_id] = artifact_id

    links_by_artifact: dict[str, list[ArtifactProductLink]] = {}
    for link in product_links:
        artifact_id = _required_id(link.catalog_artifact_id, "link.catalog_artifact_id")
        product_id = _required_id(link.product_id, "link.product_id")
        if link.relation_type not in {"PRIMARY", "RELATED"}:
            raise CatalogProjectionError(
                "UNKNOWN_RELATION_TYPE",
                "Only PRIMARY and RELATED artifact-product relations may be projected.",
            )
        links_by_artifact.setdefault(artifact_id, []).append(
            ArtifactProductLink(artifact_id, product_id, link.relation_type)
        )

    output: list[ProjectedRelation] = []
    seen_record_ids: set[str] = set()

    for artifact_id in sorted(eligible_by_artifact, key=lambda value: value.encode("utf-8")):
        eligible = eligible_by_artifact[artifact_id]
        links = links_by_artifact.get(artifact_id, [])
        primaries = [link for link in links if link.relation_type == "PRIMARY"]
        if len(primaries) != 1:
            raise CatalogProjectionError(
                "PRIMARY_RELATION_CARDINALITY_INVALID",
                "Every eligible artifact must have exactly one PRIMARY relation.",
            )
        if primaries[0].product_id in quarantined_product_ids:
            raise CatalogProjectionError(
                "PRIMARY_PRODUCT_QUARANTINED",
                "A PRIMARY product with unresolved quarantine must not enter the eligibility set.",
            )

        for link in links:
            record_id = eligible.version_id + ":" + link.product_id
            if record_id in seen_record_ids:
                raise CatalogProjectionError(
                    "DUPLICATE_RECORD_ID",
                    "More than one projected relation produced the same record_id.",
                )
            seen_record_ids.add(record_id)
            conflict_hidden = (
                link.relation_type == "RELATED"
                and link.product_id in quarantined_product_ids
            )
            output.append(
                ProjectedRelation(
                    record_id=record_id,
                    catalog_artifact_id=artifact_id,
                    publication_id=eligible.publication_id,
                    version_id=eligible.version_id,
                    product_id=link.product_id,
                    relation_type=link.relation_type,
                    is_conflict_hidden=conflict_hidden,
                    download_capable=(
                        not conflict_hidden
                        and eligible.version_id in downloadable_version_ids
                    ),
                )
            )

    return sorted(output, key=lambda row: row.record_id.encode("utf-8"))


def project_availability(
    blob_state: str,
    *,
    version_downloadable: bool,
    recoverable_source_available: bool,
    refill_job_queued: bool,
) -> str:
    """Apply the D1 design C8 customer availability mapping."""
    if version_downloadable:
        return "AVAILABLE"
    if blob_state in {"UPLOAD_PENDING", "UPLOADING", "VERIFYING"}:
        return "PENDING_CACHE"
    if blob_state == "ABSENT":
        return "PENDING_CACHE" if recoverable_source_available else "UNAVAILABLE"
    if blob_state == "DELETE_PENDING":
        return (
            "PENDING_CACHE"
            if recoverable_source_available and refill_job_queued
            else "UNAVAILABLE"
        )
    return "UNAVAILABLE"


def partition_records(
    rows: Iterable[ProjectedRelation],
    *,
    max_rows: int,
) -> list[RecordShard]:
    """Create deterministic contiguous row-count shards with a caller cap.

    max_rows is required and is not a committed production capacity limit.
    Byte ceilings and compression/member limits remain separate acceptance gates.
    """
    if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows <= 0:
        raise ValueError("max_rows must be a positive integer")

    ordered = sorted(rows, key=lambda row: row.record_id.encode("utf-8"))
    ids = [row.record_id for row in ordered]
    if len(ids) != len(set(ids)):
        raise CatalogProjectionError(
            "DUPLICATE_RECORD_ID",
            "Cannot partition a projection containing duplicate record_id values.",
        )

    shards: list[RecordShard] = []
    for offset in range(0, len(ordered), max_rows):
        chunk = tuple(ordered[offset : offset + max_rows])
        shards.append(
            RecordShard(
                shard_number=len(shards),
                rows=chunk,
                min_record_id=chunk[0].record_id,
                max_record_id=chunk[-1].record_id,
            )
        )
    return shards
