"""Publish the sample agents with the real `catalog` commands against the real docket.

Runs in the catalog image, on a copy of agent-catalog with the agents of local/agents added. The
registry's tool, team, model and skill entries are the one-time setup of the security team;
packages go through `catalog eval`, `build` and `release`. The eval evidence is NOT real: see
rule_executor.py. `publish.py bump` releases a new version of ticket-helper with one more tool
and prints it.
"""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
import yaml
from catalog_kit.package import load_package
from catalog_kit.tools import load_tools, schema_hash
from released import AGENTS

CATALOG = Path("/tmp/catalog")


def prepare() -> None:
    shutil.copytree("/catalog", CATALOG, ignore=shutil.ignore_patterns(".*", "__pycache__"))
    for folder in ("agents", "evals"):
        shutil.copytree(Path("/local") / folder, CATALOG / folder, dirs_exist_ok=True)


def register_catalogs(agents: tuple[str, ...]) -> None:
    tools = load_tools(CATALOG / "tools")
    entries: dict[str, dict[str, object]] = {}
    scopes = {scope for tool in tools.values() for scope in tool["required_scopes"]}
    # The four Jira and GitHub tools are registered whether or not an agent here uses them.
    wanted = {name for name in tools if name.startswith(("jira.", "github."))}
    for name in agents:
        spec = load_package(CATALOG / "agents" / name, tools).spec
        scopes |= set(spec["data_scopes"])
        wanted |= set(spec["tools"])
        entries[f"teams/{spec['owner']}"] = {"on_call": "local", "allowed_scopes": []}
        entries[f"models/{spec['model']}"] = {
            "provider": "internal",
            "version": "2026-09",
            "released_at": "2026-09-01",
        }
        for skill in spec["skills"]:
            entries[f"skills/{skill}"] = {"owner": spec["owner"]}
    for name in sorted(wanted):
        tool = tools[name]
        entries[f"tools/{name}"] = {
            "owner": "claims-team",
            "kind": tool["kind"],
            "required_scopes": tool["required_scopes"],
            "schema_hash": schema_hash(name, tool["description"], tool["input_schema"]),
        }
    with httpx.Client(
        base_url=os.environ["REGISTRY_URL"],
        headers={"Authorization": f"Bearer {os.environ['REGISTRY_API_KEY']}"},
        timeout=20,
    ) as docket:
        for path, payload in entries.items():
            if path.startswith("teams/"):
                payload["allowed_scopes"] = sorted(scopes)
            docket.put(f"/v1/catalogs/{path}", json=payload).raise_for_status()


def catalog(*args: str) -> None:
    subprocess.run(["/opt/venv/bin/catalog", "--root", str(CATALOG), *args], check=True)


def release(agent: str) -> None:
    result = f"/tmp/{agent}.json"
    catalog("eval", agent, "--out", result, "--sign-key-env", "EVAL_SIGNING_KEY")
    catalog("build", agent, "--store", "/store", "--out", "/tmp/dist")
    catalog("release", agent, "--result", result, "--store", "/store")


def bump() -> str:
    path = CATALOG / "agents" / "ticket-helper" / "agent.yaml"
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    spec["version"] = f"1.0.{int(time.time())}"
    spec["tools"].append("github.get_pr")
    spec["data_scopes"].append("github:read")
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return str(spec["version"])


def main() -> None:
    prepare()
    if sys.argv[1:] == ["bump"]:
        version = bump()
        register_catalogs(("ticket-helper",))
        release("ticket-helper")
        print(f"released ticket-helper {version}")
        return
    register_catalogs(AGENTS)
    for agent in AGENTS:
        release(agent)


main()
