from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError
from conftest import Registry, free_port

from audit_jobs.__main__ import main

MINIO_IMAGE = (
    "cgr.dev/chainguard/minio"
    "@sha256:bfa661bc333439608b9b8c84e97db9c9129345c03f200de971f75ab80f97f01b"
)


def run(capsys: pytest.CaptureFixture[str]) -> tuple[int, dict[str, object]]:
    code = main(["archive"])
    return code, json.loads(capsys.readouterr().out)


def unlock(worm: Path) -> None:
    for path in [worm, *worm.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


def test_the_archive_is_delivered_and_a_changed_file_is_caught(
    registry: Registry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    worm = tmp_path / "worm"
    monkeypatch.setenv("AUDIT_WORM_DIR", str(worm))
    monkeypatch.setenv("AUDIT_WORK_DIR", str(tmp_path / "work"))
    registry.publish("claim-triage", "1.0.0", "sha256:" + "a" * 64)
    try:
        assert run(capsys)[0] == 0
        registry.publish("claim-triage", "1.1.0", "sha256:" + "b" * 64)
        assert run(capsys)[0] == 0
        first, second = sorted(worm.glob("delivery-*"))
        backup = tmp_path / "backup"
        shutil.copytree(second, backup)
        unlock(worm)

        archive = next(second.glob("*.jsonl"))
        archive.write_text(archive.read_text().replace("claim-triage", "claim-tria9e", 1))
        code, report = run(capsys)
        assert code == 1 and "digest mismatch" in str(report["findings"])
        unlock(worm)

        # File and manifest rewritten together: the rows no longer match the signed root.
        manifest = archive.with_suffix(".manifest.json")
        body = json.loads(manifest.read_text())

        def rewrite() -> None:
            body["file_sha256"] = "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(body))

        rewrite()
        code, report = run(capsys)
        assert code == 1 and "does not match its leaf" in str(report["findings"])
        unlock(worm)

        # Passed off as the older format, whose rows docket cannot check: the log still tells.
        rows = [json.loads(line) for line in archive.read_text().splitlines()]
        old = [{k: v for k, v in row.items() if k != "leaf_version"} for row in rows]
        archive.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in old))
        body["format"] = "docket-audit-archive/1"
        rewrite()
        code, report = run(capsys)
        assert code == 1 and "differs from the audit log" in str(report["findings"])
        unlock(worm)

        archive.unlink()
        code, report = run(capsys)
        assert code == 1 and "missing" in str(report["findings"])
    finally:
        unlock(worm)


@pytest.fixture
def minio() -> Iterator[str]:
    port = free_port()
    name = f"platform-ops-minio-{port}"
    subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "--memory", "384m"]
        + ["-p", f"127.0.0.1:{port}:9000"]
        + ["-e", "MINIO_ROOT_USER=test", "-e", "MINIO_ROOT_PASSWORD=test-secret"]
        + [MINIO_IMAGE, "server", "/tmp/data"],
        check=True,
        capture_output=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{url}/minio/health/live").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def test_delivery_to_s3_with_object_lock(
    registry: Registry,
    minio: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    s3 = boto3.client(
        "s3",
        endpoint_url=minio,
        aws_access_key_id="test",
        aws_secret_access_key="test-secret",
        region_name="us-east-1",
    )
    s3.create_bucket(Bucket="audit", ObjectLockEnabledForBucket=True)
    for name, value in {
        "WORM_S3_ENDPOINT": minio,
        "WORM_S3_BUCKET": "audit",
        "WORM_S3_ACCESS_KEY": "test",
        "WORM_S3_SECRET_KEY": "test-secret",
        "AUDIT_WORK_DIR": str(tmp_path / "work"),
    }.items():
        monkeypatch.setenv(name, value)
    os.environ.pop("AUDIT_WORM_DIR", None)
    registry.publish("claim-triage", "1.0.0", "sha256:" + "a" * 64)
    code, report = run(capsys)
    assert code == 0, report
    versions = s3.list_object_versions(Bucket="audit")["Versions"]
    assert len(versions) == 3
    with pytest.raises(ClientError, match="AccessDenied|WORM"):
        s3.delete_object(Bucket="audit", Key=versions[0]["Key"], VersionId=versions[0]["VersionId"])
