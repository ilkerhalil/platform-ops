"""What is published and approved in docket, read through its HTTP API."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

import httpx

LIVE = {"active", "canary", "draining"}  # draining runs still call tools


class Published(NamedTuple):
    tenant: str
    agent: str
    version: str
    env: str
    region: str
    status: str
    state: str
    manifest_hash: str


class Rule(NamedTuple):
    tenant: str
    agent: str
    version: str
    env: str
    policy_hash: str
    rego: str


class Docket:
    def __init__(self, url: str, key: str) -> None:
        self._http = httpx.Client(
            base_url=url, headers={"Authorization": f"Bearer {key}"}, timeout=20
        )

    def _get(self, path: str, **params: Any) -> Any:
        response = self._http.get(path, params=params)
        response.raise_for_status()
        return response.json()

    def _agents(self) -> Iterator[tuple[str, str]]:
        offset = 0
        while True:
            page = self._get("/v1/agents", limit=500, offset=offset)
            for row in page["agents"]:
                yield row["tenant"], row["name"]
            offset += 500
            if offset >= page["total"]:
                return

    def published(self, envs: Sequence[str]) -> list[Published]:
        """Cheap listing (no policy export, so no audit event in docket)."""
        out: set[Published] = set()
        for tenant, agent in self._agents():
            base = f"/v1/agents/{tenant}/{agent}"
            deployments = self._get(f"{base}/deployments")["deployments"]
            wanted = [d for d in deployments if d["env"] in envs and d["status"] in LIVE]
            if not wanted:
                continue
            versions = {v["semver"]: v for v in self._get(f"{base}/versions")["versions"]}
            for d in wanted:
                version = versions[d["semver"]]
                out.add(
                    Published(
                        tenant,
                        agent,
                        d["semver"],
                        d["env"],
                        d["region"],
                        d["status"],
                        version["state"],
                        version["manifest_hash"],
                    )
                )
        return sorted(out)

    def rules(self, published: Sequence[Published]) -> list[Rule]:
        out: dict[tuple[str, str, str, str], Rule] = {}
        for p in published:
            key = (p.tenant, p.agent, p.version, p.env)
            if key in out:
                continue
            body = self._get(
                f"/v1/agents/{p.tenant}/{p.agent}/versions/{p.version}/policy",
                format="rego",
                env=p.env,
                region=p.region,
            )
            out[key] = Rule(*key, body["policy_hash"], body["policy"])
        return [out[key] for key in sorted(out)]

    def tool_hashes(self, tenants: Sequence[str]) -> dict[str, dict[str, str | None]]:
        """Per tenant, every catalogued tool and its approved ``schema_hash``, if any."""
        return {
            tenant: {
                tool["name"]: tool.get("schema_hash")
                for tool in self._get("/v1/catalogs/tools", tenant=tenant)["tools"]
            }
            for tenant in tenants
        }

    def close(self) -> None:
        self._http.close()
