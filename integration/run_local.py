#!/usr/bin/env python3
"""Run the stage-1 platform locally on fixed ports (8400-8404).

    .venv/bin/python scripts/run_local.py

State goes to `.local-data/` (SQLite files).  Ctrl-C stops every process.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / ".local-data"


def main() -> int:
    DATA.mkdir(exist_ok=True)
    py = sys.executable
    base = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            str(ROOT / d)
            for d in ["platform-ops", "agent-catalog", "agent-gateway", "agent-runtime", "platform-api"]
        ),
    }
    specs = [
        ("ops", [py, "-m", "uvicorn", "platform_ops.app:app", "--host", "127.0.0.1", "--port", "8404", "--log-level", "warning"],
         {"PLATFORM_OPS_DB": str(DATA / "ops.db")}),
        ("gateway", [py, "-m", "uvicorn", "agent_gateway.app:app", "--host", "127.0.0.1", "--port", "8402", "--log-level", "warning"],
         {"GATEWAY_DB": str(DATA / "gateway.db"), "MODEL_MODE": "stub"}),
        ("runtime", [py, "-m", "uvicorn", "agent_runtime.app:app", "--host", "127.0.0.1", "--port", "8403", "--log-level", "warning"],
         {"RUNTIME_DB": str(DATA / "runtime.db"), "GATEWAY_URL": "http://127.0.0.1:8402", "OPS_URL": "http://127.0.0.1:8404"}),
        ("api", [py, "-m", "uvicorn", "platform_api.app:app", "--host", "127.0.0.1", "--port", "8401", "--log-level", "warning"],
         {"PLATFORM_API_DB": str(DATA / "api.db"), "RUNTIME_URL": "http://127.0.0.1:8403",
          "OPS_URL": "http://127.0.0.1:8404", "CATALOG_DIR": os.environ.get("CATALOG_DIR", str(ROOT / "agent-catalog"))}),
        ("console", [py, str(ROOT / "agent-console" / "serve.py"), "--port", "8400"], {}),
    ]
    procs: list[subprocess.Popen] = []
    try:
        for _name, args, extra in specs:
            procs.append(subprocess.Popen(args, cwd=str(ROOT), env={**base, **extra}))
        for port in (8401, 8402, 8403, 8404):
            for _ in range(100):
                try:
                    if httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.1)
        print("platform-api  http://127.0.0.1:8401")
        print("agent-console http://127.0.0.1:8400/?api=http://127.0.0.1:8401")
        print("gateway 8402, runtime 8403, platform-ops 8404")
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        for proc in procs:
            proc.send_signal(signal.SIGTERM)
        for proc in procs:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
