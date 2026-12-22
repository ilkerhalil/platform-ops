"""OPS-07 on the running stack: cost per agent is there; `--alarm` waits for the registry alarm.

`make smoke-monitoring` runs both, stopping docket before the second.
"""

import sys
import time

import httpx

PROMETHEUS = "http://prometheus:9090/api/v1"


def until(what: str, path: str, params: dict[str, str], match: str) -> None:
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if match in httpx.get(f"{PROMETHEUS}/{path}", params=params).text:
            print(f"ok: {what}")
            return
        time.sleep(3)
    raise SystemExit(f"monitoring: timed out waiting for {what}")


if "--alarm" in sys.argv:
    until("alarm PlatformRegistryUnreachable is firing", "query",
          {"query": 'ALERTS{alertname="PlatformRegistryUnreachable",alertstate="firing"}'},
          "PlatformRegistryUnreachable")  # fmt: skip
else:
    until("cost per agent", "query", {"query": "platform_cost_month_usd"}, "claim-triage")
    until("docket is scraped", "query", {"query": 'up{job="docket"} == 1'}, "docket")
