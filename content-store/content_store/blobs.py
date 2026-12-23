"""Encrypted objects in an S3 compatible store, addressed by the digest of what they hold.

The key is the sha256 of the masked plaintext: nothing derived from the unmasked text is kept.
Deduplication is decided on that digest before encryption, so every object can get a random
AES-GCM nonce; the store itself only ever sees ciphertext under ``<tenant>/<digest>``.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from platform_contracts import mask_value


def encode(item: Any) -> tuple[str, bytes]:
    """``(digest, bytes)`` of one item after masking. Key order is kept as the model saw it."""
    data = json.dumps(
        mask_value(item), ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    return "sha256:" + hashlib.sha256(data).hexdigest(), data


class Blobs:
    def __init__(
        self,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        keys_dir: Path,
        active_key: str,
    ) -> None:
        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name="us-east-1",
            config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
        )
        self._bucket = bucket
        self._keys = {p.stem: AESGCM(p.read_bytes()) for p in sorted(keys_dir.glob("*.key"))}
        if active_key not in self._keys:
            raise ValueError(f"no key {active_key!r} in {keys_dir}")
        self._active = active_key

    def ensure_bucket(self) -> None:
        try:
            self._s3.head_bucket(Bucket=self._bucket)
        except ClientError:
            self._s3.create_bucket(Bucket=self._bucket)

    @staticmethod
    def _name(tenant: str, digest: str) -> str:
        return f"{tenant}/{digest.removeprefix('sha256:')}"

    def put(self, tenant: str, digest: str, data: bytes) -> None:
        name = self._name(tenant, digest)
        nonce = os.urandom(12)
        header = self._active.encode() + b"\n"
        sealed = self._keys[self._active].encrypt(nonce, data, name.encode())
        self._s3.put_object(Bucket=self._bucket, Key=name, Body=header + nonce + sealed)

    def get(self, tenant: str, digest: str) -> bytes:
        name = self._name(tenant, digest)
        body = self._s3.get_object(Bucket=self._bucket, Key=name)["Body"].read()
        key_id, rest = body.split(b"\n", 1)
        data = self._keys[key_id.decode()].decrypt(rest[:12], rest[12:], name.encode())
        if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"object {name} does not match its digest")
        return data

    def pages(self) -> Iterator[list[tuple[str, str]]]:
        """``(tenant, digest)`` of every object in the bucket, a thousand at most at a time."""
        for page in self._s3.get_paginator("list_objects_v2").paginate(Bucket=self._bucket):
            names = [item["Key"].split("/", 1) for item in page.get("Contents", [])]
            yield [(tenant, f"sha256:{digest}") for tenant, digest in names]

    def delete(self, tenant: str, digest: str) -> None:
        self._s3.delete_object(Bucket=self._bucket, Key=self._name(tenant, digest))
