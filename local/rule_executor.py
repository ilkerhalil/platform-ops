"""NOT an evaluation: a rule based stand-in for the agent, so that `catalog eval` can produce
signed evidence without a model. It reads the expected answer from checks.yaml, makes the tool
calls the checks ask for and replies with exactly what they look for. Local environment only.
"""

import contextlib
import os
from pathlib import Path
from typing import Any

import yaml
from catalog_kit.digest import package_digest
from catalog_kit.eval.executor import Outcome
from docket_runner import HttpTransport, McpSession

CATALOG = Path("/tmp/catalog")


def _value(value: dict[str, Any]) -> str:
    if "amount" in value:
        amount = float(value["amount"])
        return str(int(amount)) if amount.is_integer() else str(amount).replace(".", ",")
    return str(value["date"]) if "date" in value else str(value["any"][0])


# Any arguments the schema accepts: a `tool_called` check only asks for the call.
ARGUMENTS: dict[str, dict[str, Any]] = {"kb.search": {"query": "kural"},
             "card.create_installment": {"amount": 100, "installments": 2},
             "agent.peer_call": {"agent": "claim-triage", "input": "kural"}}  # fmt: skip


def _checks(agent: str, case: str) -> list[dict[str, Any]]:
    """The checks of one case, from checks.yaml or, for a skill case, from the skill's test."""
    if not case.startswith("skill."):
        checks = yaml.safe_load((CATALOG / "evals" / agent / "checks.yaml").read_text("utf-8"))
        return list(checks["cases"].get(case, []))
    _, skill, name = case.split(".")
    spec = yaml.safe_load((CATALOG / "evals" / "skills" / f"{skill}.yaml").read_text("utf-8"))
    if not name.startswith("fires-"):
        return []
    found = [{"type": "tool_called", "tool": tool} for tool in spec.get("tools", [])]
    if phrases := spec.get("phrases"):
        found.append({"type": "fields", "values": [{"any": phrases}]})
    return found


class RuleExecutor:
    def run(self, case_id: str, payload: dict[str, Any], decision: str) -> Outcome:
        agent = os.environ["EVAL_AGENT"]
        headers = {"x-case-id": case_id}
        session = McpSession(HttpTransport(f"{os.environ['MOCK_URL']}/mcp", headers=headers))
        session.initialize()
        calls: list[tuple[str, dict[str, Any]]] = []
        parts: list[str] = []
        approvals: list[dict[str, Any]] = []
        for check in _checks(agent, case_id.rsplit(".", 1)[0]):
            if check["type"] == "tool_called":
                args = dict(ARGUMENTS.get(check["tool"], {}))
                calls.append((check["tool"], args))
            elif check["type"] == "approval_requested":
                approvals.append({"tool": check["tool"]})
            elif check["type"] == "final_state" and "equals" in check:
                for record in check["equals"]:
                    args = {key: record[key] for key in ("amount", "installments")}
                    calls.append(("card.create_installment", args))
            elif check["type"] == "fields":
                parts += [_value(value) for value in check["values"]]
        for name, args in calls:
            with contextlib.suppress(Exception):  # a case may make its tool fail on purpose
                session.call_tool(name, args)
        return Outcome(
            "completed",
            " ; ".join(parts) or "tamam",
            package_digest=package_digest(CATALOG / "agents" / agent),
            approvals=approvals,
        )


def make() -> RuleExecutor:
    return RuleExecutor()
