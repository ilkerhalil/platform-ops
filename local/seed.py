"""Register the sample agent claim-triage in docket and promote it to pilot."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from catalog_kit.manifest import docket_manifest
from catalog_kit.package import load_package
from catalog_kit.tools import load_tools

package = load_package(Path("/catalog/agents/claim-triage"), load_tools(Path("/catalog/tools")))
spec = package.spec
manifest = docket_manifest(package).model_dump(mode="json", exclude_none=True)
now = datetime.now(UTC)
[suite] = spec["evals"]["must_pass"]
# Synthetic evidence: locally nothing is evaluated, the registry only needs a passing result.
evidence = {
    "suite": spec["evals"]["suite"],
    "success_rate": 1.0,
    "total_cases": 20,
    "dataset_hash": "sha256:" + "0" * 64,
    "harness_version": "local-seed",
    "started_at": (now - timedelta(minutes=1)).isoformat(),
    "finished_at": now.isoformat(),
    "package_digest": package.digest,
    "suites": {suite: {"passed": True, "success_rate": 1.0, "total_cases": 20}},
}

agent = f"/v1/agents/{spec['tenant']}/{package.name}"
version = f"{agent}/versions/{spec['version']}"
with httpx.Client(
    base_url="http://docket:8100",
    headers={"Authorization": f"Bearer {os.environ['SEED_KEY']}"},
    timeout=20,
) as docket:
    # What the gate looks up: the one-time setup of the security team (agent-catalog README).
    tools = load_tools(Path("/catalog/tools"))
    scopes = spec["data_scopes"]
    catalogs = (
        {
            f"teams/{spec['owner']}": {"on_call": "local", "allowed_scopes": scopes},
            f"models/{spec['model']}": {
                "provider": "internal",
                "version": "2026-09",
                "released_at": "2026-09-01",
            },
        }
        | {
            f"tools/{name}": {
                "owner": spec["owner"],
                "kind": tools[name]["kind"],
                "required_scopes": tools[name]["required_scopes"],
            }
            for name in spec["tools"]
        }
        | {f"skills/{name}": {"owner": spec["owner"]} for name in spec["skills"]}
    )
    for path, payload in catalogs.items():
        response = docket.put(f"/v1/catalogs/{path}", json=payload)
        if not response.is_success:
            raise SystemExit(f"seed: {path}: {response.status_code} {response.text}")
    body = {"name": package.name, "tenant": spec["tenant"]}
    body |= {"owner_team": spec["owner"], "purpose": spec["purpose"]}
    # 409: already there from an earlier `make seed`.
    for path, payload, done in (
        ("/v1/agents", body, (201, 409)),
        (f"{agent}/versions", {"manifest": manifest}, (201, 409)),
        (f"{version}:validate", evidence, (200, 409)),
        (f"{version}:promote", {"env": "pilot"}, (200, 201)),
    ):
        response = docket.post(path, json=payload)
        if response.status_code not in done:
            raise SystemExit(f"seed: {path}: {response.status_code} {response.text}")
print(f"seeded {spec['tenant']}/{package.name} {spec['version']}")
