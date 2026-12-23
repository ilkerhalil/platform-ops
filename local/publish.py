"""Publish the sample agents with the real `catalog` commands against the real docket.

Runs in the catalog image. The registry's tool, team, model and skill entries are the one-time
setup of the security team; packages go through `catalog eval`, `build` and `release`. The eval
evidence is NOT real: see rule_executor.py.
"""

import os
import subprocess
from pathlib import Path

import httpx
from catalog_kit.package import load_package
from catalog_kit.tools import load_tools

CATALOG = Path("/catalog")
AGENTS = ("claim-triage", "statement-summary", "claim-taksit")


def register_catalogs() -> None:
    tools = load_tools(CATALOG / "tools")
    entries: dict[str, dict[str, object]] = {}
    for name in AGENTS:
        spec = load_package(CATALOG / "agents" / name, tools).spec
        entries[f"teams/{spec['owner']}"] = {"on_call": "local", "allowed_scopes": []}
        entries[f"models/{spec['model']}"] = {
            "provider": "internal",
            "version": "2026-09",
            "released_at": "2026-09-01",
        }
        for tool in spec["tools"]:
            entries[f"tools/{tool}"] = {
                "owner": spec["owner"],
                "kind": tools[tool]["kind"],
                "required_scopes": tools[tool]["required_scopes"],
            }
        for skill in spec["skills"]:
            entries[f"skills/{skill}"] = {"owner": spec["owner"]}
    scopes = sorted({scope for tool in tools.values() for scope in tool["required_scopes"]})
    with httpx.Client(
        base_url=os.environ["REGISTRY_URL"],
        headers={"Authorization": f"Bearer {os.environ['REGISTRY_API_KEY']}"},
        timeout=20,
    ) as docket:
        for path, payload in entries.items():
            if path.startswith("teams/"):
                payload["allowed_scopes"] = scopes
            docket.put(f"/v1/catalogs/{path}", json=payload).raise_for_status()


def catalog(*args: str) -> None:
    subprocess.run(["/opt/venv/bin/catalog", "--root", str(CATALOG), *args], check=True)


register_catalogs()
for agent in AGENTS:
    result = f"/tmp/{agent}.json"
    catalog("eval", agent, "--out", result, "--sign-key-env", "EVAL_SIGNING_KEY")
    catalog("build", agent, "--store", "/store", "--out", "/tmp/dist")
    catalog("release", agent, "--result", result, "--store", "/store")
