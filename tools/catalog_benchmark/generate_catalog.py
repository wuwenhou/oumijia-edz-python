#!/usr/bin/env python3
"""Deterministic, resumable synthetic catalogue generator for M2.

Synthetic data only: no Telegram, production, customer or personal data.
The workload is defined by tools/catalog_benchmark/profile_m2.json and is
shared with the Windows side so both tests use the same profile.

Usage:
  python generate_catalog.py --db /tmp/m2/catalog.db --profile profile_m2.json \
      --schema docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql \
      --checkpoint /tmp/m2/checkpoint.json --batch-size 50000 [--limit-artifacts N] [--fts]

Checkpointing: each completed batch commits and atomically rewrites the
checkpoint JSON. Re-running resumes at the recorded batch boundaries.
"""
import argparse
import hashlib
import json
import os
import random
import sqlite3
import time
import unicodedata
from pathlib import Path

WORDS_VI = ["máy", "khởi động", "động cơ", "cảm biến", "van", "khí nén", "tủ điện", "điều khiển",
            "rơ le", "bộ biến tần", "đầu nối", "dây cáp", "bảo vệ", "mô đun", "công tắc"]
WORDS_AC = ["Motor", "Sensor", "Valve", "Drive", "Relay", "Switch", "Contactor", "Breaker",
            "Module", "Cable", "Terminal", "Housing"]
BRANDS = [("SIE", "Siemens"), ("RIT", "Rittal"), ("FES", "Festo"), ("MIT", "Mitsubishi Electric"),
          ("ABB", "ABB"), ("SCH", "Schneider Electric"), ("CHT", "Chint"), ("LS", "LS Electric"),
          ("OMR", "Omron"), ("DEL", "Delta"), ("THB", "Theben"), ("SEW", "SEW-EURODRIVE")]


def rng_for(seed, kind, batch):
    return random.Random(f"{seed}:{kind}:{batch}")


def ascii_alias(text):
    normalized = unicodedata.normalize("NFD", text)
    return "".join(c for c in normalized if unicodedata.category(c) != "Mn")


def normalize_key(name):
    return unicodedata.normalize("NFC", Path(str(name)).name).lower()


def save_checkpoint(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_checkpoint(path):
    path = Path(path)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"profile_id": None, "phases": {}}


def statement_batches(sql_text):
    return [chunk.strip() for chunk in sql_text.split(";") if chunk.strip()]


def create_schema(db, schema_path):
    db.executescript(Path(schema_path).read_text(encoding="utf-8").replace("PRAGMA foreign_keys = ON;", ""))


def seed_registry(db):
    db.execute("INSERT OR IGNORE INTO client_versions VALUES('0.8.0.8',0,8,0,8)")
    db.execute("INSERT OR IGNORE INTO client_versions VALUES('2.0.0.0',2,0,0,0)")
    db.execute("""INSERT OR IGNORE INTO catalog_schema_cohorts VALUES
        (3,'cohort-3','0.8.0.8','2.0.0.0',1,1,'2026-12-12')""")


def gen_manufacturers(db, profile, checkpoint):
    total = profile["counts"]["manufacturers"]
    done = checkpoint["phases"].get("manufacturers", 0)
    if done >= total:
        return done
    rng = rng_for(profile["seed"], "manufacturers", 0)
    with db:
        for i in range(done, total):
            code, name = BRANDS[i % len(BRANDS)]
            canonical = f"{name} {i // len(BRANDS) + 1}" if i >= len(BRANDS) else name
            db.execute("INSERT INTO manufacturers VALUES(?,?,?,?)",
                       (f"m{i:05d}", canonical, canonical.lower(), "2026-12-12T00:00:00Z"))
    checkpoint["phases"]["manufacturers"] = total
    return total


def gen_products(db, profile, checkpoint, batch_size):
    total = profile["counts"]["products"]
    done = checkpoint["phases"].get("products", 0)
    for start in range(done, total, batch_size):
        end = min(start + batch_size, total)
        rng = rng_for(profile["seed"], "products", start // batch_size)
        rows = []
        for i in range(start, end):
            code, _ = BRANDS[i % len(BRANDS)]
            series = rng.choice(["3RV", "6ES", "A02", "CP1", "FR", "VFD", "SIR", "M22", "RIT", "FES"])
            number = f"{rng.randint(1000, 99999)}-{rng.choice('ABCDEFGHJKLMNPRSTUVWXYZ')}{rng.randint(10, 99)}"
            part = f"{code}.{series}{rng.randint(1000, 99999)}-{i:08d}"
            words = rng.choices(WORDS_VI + WORDS_AC, k=rng.randint(2, 5))
            description = " ".join(words) + f" {rng.randint(1, 999)}"
            ean = None if rng.random() < 0.7 else f"{rng.randint(10**11, 10**12 - 1):012d}"
            rows.append((f"p{i:08d}", part, f"m{i % profile['counts']['manufacturers']:05d}",
                         f"{series}{number}", part.lower(), None, f"{BRANDS[i % len(BRANDS)][1]} {description}",
                         description, ean, "MATCHED", "2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z"))
        with db:
            db.executemany("""INSERT OR IGNORE INTO products(product_id,eplan_part_key,manufacturer_id,
                manufacturer_part_number,mpn_normalized,product_group_id,canonical_name,description,ean,
                identity_status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
        checkpoint["phases"]["products"] = end
        save_checkpoint(checkpoint["_path"], checkpoint)
        print(f"products {end}/{total}", flush=True)
    return total


def gen_artifacts(db, profile, checkpoint, batch_size, limit=None):
    total = profile["counts"]["artifacts"]
    if limit:
        total = min(total, limit)
    done = checkpoint["phases"].get("artifacts", 0)
    for start in range(done, total, batch_size):
        end = min(start + batch_size, total)
        rng = rng_for(profile["seed"], "artifacts", start // batch_size)
        artifacts, publications, blobs, versions = [], [], [], []
        for i in range(start, end):
            code, brand = BRANDS[i % len(BRANDS)]
            part = f"{code}.{rng.choice(['3RV', '6ES', 'A02', 'CP1', 'FR', 'VFD'])}{rng.randint(1000, 99999)}"
            style = rng.random()
            if style < 0.4:
                name = f"{brand}_{rng.randint(1, 500)}.edz"
            elif style < 0.7:
                name = f"{part}.edz"
            elif style < 0.85:
                name = f"{part.lower()}.edz"
            elif style < 0.95:
                name = f"{part} ({rng.randint(1, 3)}).edz"
            else:
                name = f"EDZ_{rng.choice([2024, 2025, 2026])}-{rng.randint(1, 9999)}.edz"
            key = normalize_key(name)
            sha = hashlib.sha256(f"blob-{profile['seed']}-{i}".encode()).hexdigest()
            roll = rng.random()
            if roll < profile["size_distribution_mib"]["lt_10"]:
                size = rng.randint(50 * 1024, 10 * 1024**2)
            elif roll < 0.92:
                size = rng.randint(10 * 1024**2, 100 * 1024**2)
            elif roll < 0.995:
                size = rng.randint(100 * 1024**2, 500 * 1024**2)
            else:
                size = rng.randint(500 * 1024**2, 900 * 1024**2)
            artifacts.append((f"a{i:08d}", "EDZ", name, key, "ACTIVE",
                              "2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z"))
            publications.append((f"pub{i:08d}", f"a{i:08d}", -1001188194766, 100000 + i,
                                 "RECORDED", "2026-12-12T00:00:00Z", "ACK_V24_ACK_AT",
                                 None, None, "2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z"))
            blobs.append((f"b{i:08d}", sha, size, f"edz/sha256/{sha[:2]}/{sha}.edz", "AVAILABLE",
                          sha, size, "2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z", "2026-12-12T00:00:00Z"))
            versions.append((f"v{i:08d}", f"a{i:08d}", f"b{i:08d}", sha, size, "ACTIVE",
                             "2026-12-12T00:00:00Z"))
        with db:
            db.executemany("INSERT OR IGNORE INTO catalog_artifacts VALUES(?,?,?,?,?,?,?)", artifacts)
            db.executemany("""INSERT OR IGNORE INTO catalog_publications(publication_id,catalog_artifact_id,
                destination_id,destination_message_id,publication_state,published_at,
                published_at_source,published_at_approved_by,published_at_approved_at,
                created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""", publications)
            db.executemany("""INSERT OR IGNORE INTO blob_objects(blob_id,sha256,size_bytes,object_key,object_state,
                verified_sha256,verified_size_bytes,verified_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""", blobs)
            db.executemany("""INSERT OR IGNORE INTO artifact_versions(version_id,catalog_artifact_id,blob_id,
                sha256,size_bytes,version_state,created_at) VALUES(?,?,?,?,?,?,?)""", versions)
        checkpoint["phases"]["artifacts"] = end
        save_checkpoint(checkpoint["_path"], checkpoint)
        print(f"artifacts {end}/{total}", flush=True)
    return total


def gen_links(db, profile, checkpoint, batch_size, limit=None):
    artifacts = checkpoint["phases"].get("artifacts", 0)
    products = profile["counts"]["products"]
    done = checkpoint["phases"].get("links", 0)
    target = artifacts + artifacts // 2
    for start in range(done, target, batch_size):
        end = min(start + batch_size, target)
        rows = []
        for i in range(start, end):
            artifact = i if i < artifacts else (i - artifacts) * 2
            product = (artifact * 2654435761) % products
            relation = "PRIMARY" if i < artifacts else "RELATED"
            rows.append((f"a{artifact:08d}", f"p{product:08d}", relation, None))
        with db:
            db.executemany("INSERT OR IGNORE INTO artifact_product_links VALUES(?,?,?,?)", rows)
        checkpoint["phases"]["links"] = end
        save_checkpoint(checkpoint["_path"], checkpoint)
        print(f"links {end}/{target}", flush=True)
    return target


def populate_fts(db, profile, checkpoint, batch_size):
    done = checkpoint["phases"].get("fts", 0)
    artifacts = checkpoint["phases"].get("artifacts", 0)
    if done >= artifacts:
        return artifacts
    for start in range(done, artifacts, batch_size):
        end = min(start + batch_size, artifacts)
        rows = db.execute("""SELECT a.filename_original, COALESCE(p.description,''), COALESCE(p.eplan_part_key,'')
            FROM catalog_artifacts a
            LEFT JOIN artifact_product_links l ON l.catalog_artifact_id=a.catalog_artifact_id AND l.relation_type='PRIMARY'
            LEFT JOIN products p ON p.product_id=l.product_id
            WHERE a.catalog_artifact_id BETWEEN ? AND ?
            ORDER BY a.catalog_artifact_id""", (f"a{start:08d}", f"a{end-1:08d}")).fetchall()
        payload = [(start + offset + 1, f, t, k, ascii_alias(f + " " + t))
                   for offset, (f, t, k) in enumerate(rows)]
        with db:
            # Explicit rowid (artifact index + 1) + REPLACE makes a resumed batch idempotent.
            db.executemany("INSERT OR REPLACE INTO catalog_fts(rowid, filename, title, part_key, search_alias) VALUES(?,?,?,?,?)", payload)
        checkpoint["phases"]["fts"] = end
        save_checkpoint(checkpoint["_path"], checkpoint)
    return artifacts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--schema", required=True)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--batch-size", type=int, default=50000)
    ap.add_argument("--synchronous", default="NORMAL", choices=["OFF", "NORMAL", "FULL"])
    ap.add_argument("--limit-artifacts", type=int, default=None)
    ap.add_argument("--fts", action="store_true")
    ap.add_argument("--fts-migration", default=None)
    args = ap.parse_args()

    profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    checkpoint = load_checkpoint(args.checkpoint)
    checkpoint["_path"] = args.checkpoint
    checkpoint["profile_id"] = profile["profile_id"]
    checkpoint.setdefault("phases", {})

    db = sqlite3.connect(args.db)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute(f"PRAGMA synchronous={args.synchronous}")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA temp_store=FILE")
    started = time.time()
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_artifacts'").fetchone():
        create_schema(db, args.schema)
        seed_registry(db)
    if args.fts and args.fts_migration:
        db.executescript(Path(args.fts_migration).read_text(encoding="utf-8"))

    gen_manufacturers(db, profile, checkpoint)
    gen_products(db, profile, checkpoint, args.batch_size)
    gen_artifacts(db, profile, checkpoint, args.batch_size, args.limit_artifacts)
    gen_links(db, profile, checkpoint, args.batch_size, args.limit_artifacts)
    if args.fts:
        populate_fts(db, profile, checkpoint, args.batch_size)
    db.execute("ANALYZE")
    db.commit()
    checkpoint["elapsed_seconds"] = round(time.time() - started, 1)
    save_checkpoint(args.checkpoint, checkpoint)
    counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in
              ("manufacturers", "products", "catalog_artifacts", "catalog_publications",
               "blob_objects", "artifact_versions", "artifact_product_links")}
    if args.fts:
        counts["catalog_fts"] = db.execute("SELECT count(*) FROM catalog_fts").fetchone()[0]
    db.close()
    print(json.dumps({"db": args.db, "counts": counts, "elapsed_seconds": checkpoint["elapsed_seconds"]}, indent=1))


if __name__ == "__main__":
    main()
