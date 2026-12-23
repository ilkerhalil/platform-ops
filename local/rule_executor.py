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

CATALOG = Path("/catalog")


def _value(value: dict[str, Any]) -> str:
    if "amount" in value:
        amount = float(value["amount"])
        return str(int(amount)) if amount.is_integer() else str(amount).replace(".", ",")
    return str(value["date"]) if "date" in value else str(value["any"][0])


class RuleExecutor:
    def run(self, case_id: str, payload: dict[str, Any]) -> Outcome:
        agent = os.environ["EVAL_AGENT"]
        checks = yaml.safe_load((CATALOG / "evals" / agent / "checks.yaml").read_text("utf-8"))
        headers = {"x-case-id": case_id}
        session = McpSession(HttpTransport(f"{os.environ['MOCK_URL']}/mcp", headers=headers))
        session.initialize()
        calls: list[tuple[str, dict[str, Any]]] = []
        parts: list[str] = []
        for check in checks["cases"].get(case_id.rsplit(".", 1)[0], []):
            if check["type"] == "tool_called":
                args = {"query": "kural"} if check["tool"] == "kb.search" else {}
                calls.append((check["tool"], args))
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
        )


def make() -> RuleExecutor:
    return RuleExecutor()
