"""Backup/restore drill for the SQLite stores (stage-3 acceptance: restore drill)."""

from __future__ import annotations

import json
import sqlite3
import tarfile
import tempfile
from pathlib import Path
from typing import Any


def _table_counts(db: Path) -> dict[str, int]:
    con = sqlite3.connect(db)
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {name: int(con.execute(f"SELECT COUNT(*) FROM \"{name}\"").fetchone()[0]) for name in names}
    finally:
        con.close()


def backup_dir(src_dir: str | Path, tar_path: str | Path) -> dict[str, Any]:
    src = Path(src_dir)
    dbs = sorted(src.glob("*.db"))
    if not dbs:
        raise ValueError(f"no sqlite databases in {src}")
    manifest: dict[str, Any] = {"databases": {}}
    with tempfile.TemporaryDirectory() as tmp:
        snap = Path(tmp) / "snapshot"
        snap.mkdir()
        for db in dbs:
            target = snap / db.name
            source_con = sqlite3.connect(db)
            dest_con = sqlite3.connect(target)
            try:
                source_con.backup(dest_con)
            finally:
                dest_con.close()
                source_con.close()
            manifest["databases"][db.name] = {"tables": _table_counts(target)}
        tar = Path(tar_path)
        tar.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tar, "w:gz") as tf:
            tf.add(snap, arcname="snapshot")
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
            tf.add(manifest_path, arcname="manifest.json")
    return {"tar": str(tar), "databases": len(dbs), "tables": sum(len(v["tables"]) for v in manifest["databases"].values())}


def restore_verify(tar_path: str | Path, dst_dir: str | Path) -> dict[str, Any]:
    tar = Path(tar_path)
    dst = Path(dst_dir)
    dst.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar, "r:gz") as tf:
        tf.extractall(dst)
    manifest = json.loads((dst / "manifest.json").read_text(encoding="utf-8"))
    restored: dict[str, dict[str, int]] = {}
    for name, expected in manifest["databases"].items():
        db = dst / "snapshot" / name
        con = sqlite3.connect(db)
        try:
            check = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if check != "ok":
            raise RuntimeError(f"integrity_check failed for {name}: {check}")
        actual = _table_counts(db)
        if actual != expected["tables"]:
            raise RuntimeError(f"row counts differ for {name}: {actual} != {expected['tables']}")
        restored[name] = actual
    return {"restored": len(restored), "integrity": "ok", "tables": restored}


def drill(src_dir: str | Path, work_dir: str | Path) -> dict[str, Any]:
    work = Path(work_dir)
    backup = backup_dir(src_dir, work / "backup.tar.gz")
    restored = restore_verify(backup["tar"], work / "restore")
    return {"backup": backup, "restore": restored}
