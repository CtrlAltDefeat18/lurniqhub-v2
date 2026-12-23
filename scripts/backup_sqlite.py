#!/usr/bin/env python3
"""Online SQLite WAL-safe backup utility for LurniqHub.

Uses sqlite3's built-in online backup API so live Gunicorn workers are never
corrupted, verifies snapshot integrity, compresses to .db.gz, enforces local
retention, and optionally uploads off-host to Azure Blob Storage via an HTTPS
container SAS URL.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import http.client
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("lurniqhub.backup")


def _upload_azure_blob(gz_path: Path, container_sas_url: str) -> None:
    parsed = urlparse(container_sas_url)
    if parsed.scheme != "https" or not parsed.hostname or not parsed.query:
        raise ValueError(
            "AZURE_STORAGE_CONTAINER_SAS_URL must be an https:// container SAS URL "
            "(https://<account>.blob.core.windows.net/<container>?<sas-token>)"
        )

    container_path = parsed.path.rstrip("/")
    target_path = f"{container_path}/{gz_path.name}?{parsed.query}"
    payload = gz_path.read_bytes()

    conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=60)
    try:
        conn.request(
            "PUT",
            target_path,
            body=payload,
            headers={
                "x-ms-blob-type": "BlockBlob",
                "Content-Type": "application/gzip",
                "Content-Length": str(len(payload)),
            },
        )
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", errors="replace")
        if resp.status not in (200, 201):
            raise RuntimeError(f"Azure Blob upload failed with HTTP {resp.status}: {body[:200]}")
    finally:
        conn.close()

    log.info(
        "Uploaded %s (%d bytes) to Azure Blob host %s", gz_path.name, len(payload), parsed.hostname
    )


def _prune_old_backups(backup_dir: Path, retention_days: int) -> int:
    if retention_days <= 0:
        return 0
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    removed = 0
    for candidate in sorted(backup_dir.glob("lurniqhub-*.db.gz")):
        mtime = datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
        if mtime < cutoff:
            candidate.unlink(missing_ok=True)
            removed += 1
    if removed:
        log.info("Pruned %d backup(s) older than %d day(s)", removed, retention_days)
    return removed


def run_backup(
    db_path: Path,
    backup_dir: Path,
    retention_days: int = 14,
    container_sas_url: str = "",
) -> Path:
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database does not exist yet at {db_path}")

    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
    final_gz = backup_dir / f"lurniqhub-{stamp}.db.gz"

    with tempfile.TemporaryDirectory(dir=backup_dir) as tmp_dir:
        tmp_path = Path(tmp_dir)
        raw_snapshot = tmp_path / "snapshot.db"
        tmp_gz = tmp_path / "snapshot.db.gz"

        with (
            contextlib.closing(sqlite3.connect(str(db_path), timeout=30)) as src_conn,
            contextlib.closing(sqlite3.connect(str(raw_snapshot))) as dst_conn,
        ):
            src_conn.backup(dst_conn, pages=250, sleep=0.05)

        with contextlib.closing(sqlite3.connect(str(raw_snapshot))) as check_conn:
            verdict = check_conn.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                raise RuntimeError(f"Backup integrity check failed: {verdict}")

        with raw_snapshot.open("rb") as f_in, gzip.open(tmp_gz, "wb", compresslevel=6) as f_out:
            shutil.copyfileobj(f_in, f_out)

        tmp_gz.replace(final_gz)

    log.info("Created verified SQLite backup %s (%d bytes)", final_gz, final_gz.stat().st_size)

    if container_sas_url:
        _upload_azure_blob(final_gz, container_sas_url)

    _prune_old_backups(backup_dir, retention_days)
    return final_gz


def main() -> int:
    parser = argparse.ArgumentParser(description="Online SQLite backup utility for LurniqHub")
    parser.add_argument(
        "--db",
        default=os.getenv("DATABASE_PATH", "data/lurniqhub.db"),
        help="Path to live SQLite database",
    )
    parser.add_argument(
        "--out-dir",
        default=os.getenv("BACKUP_DIR", "backups"),
        help="Directory to write compressed .db.gz snapshots",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=int(os.getenv("BACKUP_RETENTION_DAYS", "14")),
        help="Days to retain local compressed snapshots (0 disables pruning)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Run continuously at BACKUP_INTERVAL_SECONDS (default: 21600 = 6 hours)",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=int(os.getenv("BACKUP_INTERVAL_SECONDS", "21600")),
        help="Seconds between backups when --loop is enabled",
    )
    args = parser.parse_args()

    db_path = Path(args.db)
    backup_dir = Path(args.out_dir)
    sas_url = os.getenv("AZURE_STORAGE_CONTAINER_SAS_URL", "").strip()

    if not args.loop:
        run_backup(db_path, backup_dir, args.retention_days, sas_url)
        return 0

    interval = max(60, args.interval_seconds)
    log.info(
        "Starting scheduled backup loop every %ds (db=%s, out=%s, retention=%dd, azure_blob=%s)",
        interval,
        db_path,
        backup_dir,
        args.retention_days,
        "enabled" if sas_url else "disabled",
    )
    while True:
        try:
            if db_path.exists():
                run_backup(db_path, backup_dir, args.retention_days, sas_url)
            else:
                log.info("Waiting for database file %s to be initialised...", db_path)
        except Exception:
            log.exception("Scheduled backup run failed")
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
