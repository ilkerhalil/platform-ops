"""The aggregator over docket's own Rego, built from handwritten modules."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest

from policy_bundler import bundle
from policy_bundler.docket_source import Rule


def rego(tools: str, extra: str = "", env: str = "pilot", note: str = "") -> str:
    condition = f"\tinput.action.tool in {{{tools}}}\n" if tools else ""
    return f"""package docket.a
{note}
default allow := false

allow if {{
	input.action.operation == "invoke_tool"
	input.subject.agent == "a"
	input.subject.version == "1.0.0"
	input.subject.tenant == "t"
	input.context.env == "{env}"
{condition}	every scope in {{"s"}} {{
		scope in input.subject.scopes
	}}
{extra}}}
"""


def evaluate(
    opa: str, built: bytes, directory: Path, env: str, tool: str, **context: Any
) -> dict[str, Any]:
    path = directory / "bundle.tar.gz"
    path.write_bytes(built)
    request = {
        "action": {"operation": "invoke_tool", "tool": tool},
        "subject": {"tenant": "t", "agent": "a", "version": "1.0.0", "scopes": ["s"]},
        "context": {
            "env": env,
            "pilot_group": None,
            "tainted": False,
            "batch_records": 1,
            "approval_ids": [],
        }
        | context,
    }
    (directory / "input.json").write_text(json.dumps(request))
    done = subprocess.run(
        [opa, "eval", "--bundle", str(path), "--input", str(directory / "input.json")]
        + ["data.platform.authz.decision"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)["result"][0]["expressions"][0]["value"]


PILOT_GROUP = '\tinput.context.pilot_group in {"g1"}\n\tnot bulk_without_approval\n'
BULK = """
bulk_without_approval if {
	input.context.batch_records > 1000
	not approval_for_tool
}

approval_for_tool if {
	some approved in input.context.approval_ids
	approved == input.action.tool
}
"""


def test_every_rule_of_docket_is_named(
    opa_command: str, opa_keys: tuple[Path, str], tmp_path: Path
) -> None:
    note = "\n# rule 5 (sandbox): production/unknown tools blocked: ['x.prod']\n"
    rules = [
        Rule("t", "a", "1.0.0", "pilot", "sha256:p", rego('"x.read"', PILOT_GROUP) + BULK),
        Rule("t", "a", "1.0.0", "sandbox", "sha256:q", rego('"x.mock"', env="sandbox", note=note)),
    ]
    _, built = bundle.build(rules, opa_keys[0], opa_command)

    def ask(env: str = "pilot", tool: str = "x.read", **context: Any) -> dict[str, Any]:
        return evaluate(opa_command, built, tmp_path, env, tool, **context)

    ok = ask(pilot_group="g1")
    assert ok["allow"] and ok["violations"] == [] and ok["policy_hash"] == "sha256:p"
    assert ask(pilot_group="g2")["violations"] == [{"rule": 7, "code": "outside_pilot_group"}]
    bulk = ask(pilot_group="g1", batch_records=5000)
    assert bulk["needs_approval"] and not bulk["allow"]
    assert bulk["violations"] == [{"rule": 4, "code": "bulk_without_approval"}]
    assert ask(pilot_group="g1", batch_records=5000, approval_ids=["x.read"])["allow"]
    assert ask("sandbox", "x.prod")["violations"] == [
        {"rule": 5, "code": "sandbox_production_tool"}
    ]
    assert not ask("other")["known"]

    with tarfile.open(fileobj=io.BytesIO(built)) as archive:
        names = archive.getnames()
        texts = [
            archive.extractfile(n).read().decode()  # type: ignore[union-attr]
            for n in names
            if n.startswith("/docket/")
        ]
    assert ".signatures.json" in [n.lstrip("/") for n in names]
    assert not [n for n in names if n.endswith("_test.rego")]
    # docket's body is unchanged; only the package line is ours.
    body = rules[0].rego.split("\n", 1)[1]
    assert any(t == f"package docket.pilot.t.a.v1_0_0\n{body}" for t in texts)


def test_a_manifest_without_tools_may_call_nothing(
    opa_command: str, opa_keys: tuple[Path, str], tmp_path: Path
) -> None:
    rules = [Rule("t", "a", "1.0.0", "pilot", "sha256:p", rego(""))]
    _, built = bundle.build(rules, opa_keys[0], opa_command)
    decision = evaluate(opa_command, built, tmp_path, "pilot", "x.anything")
    assert not decision["allow"]
    assert decision["violations"] == [{"rule": 1, "code": "not_in_force"}]


def test_two_names_that_become_one_package_fail_the_build() -> None:
    # docket's own name rule allows no "_" today, so this cannot be reached through its API.
    deny = "package docket.x\n\ndefault allow := false\n"
    rules = [Rule("t", name, "1.0.0", "pilot", "sha256:p", deny) for name in ("a-b", "a_b")]
    with pytest.raises(bundle.BrokenBundle, match="name collision"):
        bundle.build(rules, Path("unused.pem"), "false")
