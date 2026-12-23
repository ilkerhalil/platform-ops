"""Token ratio of the digest to the raw trace, over the recorded runs.

uv run --with tiktoken python tests/measure.py
"""

import json
from pathlib import Path

import tiktoken
from scenarios import ALL, TENANT

from trace_reader import digest, render
from trace_reader.source import _span

RECORDED = Path(__file__).parent / "recorded"


def main() -> None:
    encoding = tiktoken.get_encoding("cl100k_base")
    count = lambda text: len(encoding.encode(text))  # noqa: E731
    totals = [0, 0, 0]
    print("| run | steps | digest | raw Langfuse | raw OTLP |\n|---|---|---|---|---|")
    for scenario in ALL:
        answer = (RECORDED / f"{scenario.key}.json").read_text()
        observations = json.loads(answer)["observations"]
        steps = digest.build_steps([_span(o) for o in observations], scenario.run_id, TENANT)
        for step in steps:
            refs = step.span.attributes
            digest.set_content(
                step,
                scenario.content.get(refs.get("gen_ai.tool.call.arguments_ref", "")),
                scenario.content.get(refs.get("gen_ai.tool.call.result_ref", "")),
            )
        digest.mark(steps)
        run = {"run_id": scenario.run_id, "agent": "claim-triage", "version": "1.2.0",
               "status": "completed", "cost_usd": 0.0123}  # fmt: skip
        text = render.fence(f"{render.card(run, steps, [])}\n\n{render.step_list(steps)}")
        row = [
            count(text),
            count(answer),
            count((RECORDED / f"{scenario.key}.sent.json").read_text()),
        ]
        totals = [a + b for a, b in zip(totals, row, strict=True)]
        print(f"| {scenario.key} | {len(steps)} | {row[0]} | {row[1]} | {row[2]} |")
    print(f"total digest/raw Langfuse: {totals[0]}/{totals[1]} = {totals[0] / totals[1]:.3f}")
    print(f"total digest/raw OTLP: {totals[0]}/{totals[2]} = {totals[0] / totals[2]:.3f}")


main()
