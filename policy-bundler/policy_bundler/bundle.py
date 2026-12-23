"""One OPA bundle from the rules of all published versions: assemble, test, sign."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import tempfile
from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from .docket_source import Rule

AUTHZ = {
    name: (files("policy_bundler") / name).read_text(encoding="utf-8")
    for name in ("authz.rego", "authz_test.rego")
}
UNKNOWN_TOOL = "platform.no-such-tool"
# tenant -> tool -> approved schema_hash, None when docket has approved none.
ToolHashes = dict[str, dict[str, str | None]]


class BrokenBundle(Exception):
    """The set of rules does not compile or does not pass its tests."""


def segments(rule: Rule) -> tuple[str, str, str, str]:
    """``docket.<env>.<tenant>.<agent>.v<X>_<Y>_<Z>`` (CONTRACTS.md, "Rules")."""
    env, tenant, agent, version = (
        re.sub(r"[^A-Za-z0-9_]", "_", part)
        for part in (rule.env, rule.tenant, rule.agent, rule.version)
    )
    return env, tenant, agent, f"v{version}"


def _module(rule: Rule) -> str:
    """docket's module with only the package line changed."""
    ref = "".join(f"[{json.dumps(part)}]" for part in segments(rule))
    text, found = re.subn(r"\A\s*package [^\n]+", f"package docket{ref}", rule.rego)
    if not found:
        raise BrokenBundle(f"{rule.tenant}/{rule.agent}@{rule.version}: no package line")
    return text


def _strings(pattern: str, text: str) -> list[str]:
    match = re.search(pattern, text)
    return [json.loads(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', match[1])] if match else []


def facts(rule: Rule) -> dict[str, Any]:
    """What the aggregator needs to name the violated rule, read from docket's text."""
    allow = re.search(r"^allow if \{\n(.*?)^\}", rule.rego, re.MULTILINE | re.DOTALL)
    body = allow[1] if allow else ""
    tools = _strings(r"input\.action\.tool in \{(.*)\}\n", body)
    blocked = re.search(
        r"rule 5 \(sandbox\): production/unknown tools blocked: \[(.*)\]", rule.rego
    )
    return {
        "subject": {"tenant": rule.tenant, "agent": rule.agent, "version": rule.version},
        "policy_hash": rule.policy_hash,
        # Without a tool condition docket's rule would allow every tool (manifest with no tools).
        "closed": not tools,
        "tools": tools,
        "scopes": _strings(r"every scope in \{(.*)\} \{", body),
        "pilot_groups": _strings(r"input\.context\.pilot_group in \{(.*)\}\n", body),
        "sandbox_blocked": re.findall(r"'([^']*)'", blocked[1]) if blocked else [],
    }


def revision(rules: Sequence[Rule], tools: ToolHashes) -> str:
    text = json.dumps(
        [AUTHZ["authz.rego"], tools, *[[*r[:5], _module(r)] for r in rules]], sort_keys=True
    )
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def _data(rules: Sequence[Rule], tools: ToolHashes, rev: str) -> str:
    tree: dict[str, Any] = {}
    for rule in rules:
        env, tenant, agent, version = segments(rule)
        versions = tree.setdefault(env, {}).setdefault(tenant, {}).setdefault(agent, {})
        if version in versions:
            other = versions[version]["subject"]
            raise BrokenBundle(
                f"name collision in {env}: {other} and {facts(rule)['subject']}"
                f" both become docket.{env}.{tenant}.{agent}.{version}"
            )
        versions[version] = facts(rule)
    # `tools` is what policy-service compares the live tool schemas with.
    return (
        f"package platform_data\n\nrevision := {json.dumps(rev)}\n\n"
        f"tools := {json.dumps(tools)}\n\nfacts := {json.dumps(tree)}\n"
    )


def _tests(rules: Sequence[Rule]) -> str:
    """Every version must refuse a tool it was never given, whatever else holds."""
    out = [
        "package platform.bundle_test",
        "",
        "test_nothing_without_input if {",
        "\tnot data.platform.authz.allow with input as {}",
        "}",
    ]
    for index, rule in enumerate(rules):
        known = facts(rule)
        request = {
            "action": {"operation": "invoke_tool", "tool": UNKNOWN_TOOL},
            "subject": known["subject"] | {"scopes": known["scopes"]},
            "context": {
                "env": rule.env,
                "pilot_group": next(iter(known["pilot_groups"]), None),
                "tainted": False,
                "batch_records": 0,
                "approval_ids": [UNKNOWN_TOOL],
            },
        }
        out += [
            "",
            f"test_closed_for_unknown_tool_{index} if {{",
            f"\tnot data.platform.authz.allow with input as {json.dumps(request)}",
            "}",
        ]
    return "\n".join(out) + "\n"


def _opa(command: str, root: Path, *args: str) -> None:
    # Relative to the bundle root, or OPA puts the temporary path into the bundle.
    done = subprocess.run(
        [*shlex.split(command), *args], cwd=root, capture_output=True, text=True, timeout=120
    )
    if done.returncode:
        raise BrokenBundle(f"opa {args[0]} failed: {(done.stderr + done.stdout)[-2000:]}")


def build(
    rules: Sequence[Rule], signing_key: Path, opa: str = "opa", tools: ToolHashes | None = None
) -> tuple[str, bytes]:
    """Returns ``(revision, signed bundle)``; raises ``BrokenBundle`` otherwise."""
    tools = tools or {}
    rev = revision(rules, tools)
    with tempfile.TemporaryDirectory(prefix="bundle-") as tmp:
        root = Path(tmp) / "bundle"
        (root / "docket").mkdir(parents=True)
        for index, rule in enumerate(rules):
            (root / "docket" / f"{index}.rego").write_text(_module(rule))
        for name, text in AUTHZ.items():
            (root / name).write_text(text)
        (root / "data.rego").write_text(_data(rules, tools, rev))
        (root / "bundle_test.rego").write_text(_tests(rules))
        (root / ".manifest").write_text(
            json.dumps({"roots": ["docket", "platform", "platform_data"]})
        )
        out = Path(tmp) / "bundle.tar.gz"
        _opa(opa, root, "test", "--bundle", ".")
        _opa(
            opa,
            root,
            "build",
            "--bundle",
            ".",
            "--ignore",
            "*_test.rego",
            "--revision",
            rev,
            "--signing-key",
            str(signing_key),
            "--signing-alg",
            "ES256",
            "--output",
            str(out),
        )
        return rev, out.read_bytes()
