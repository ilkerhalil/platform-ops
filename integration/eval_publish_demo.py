#!/usr/bin/env python3
"""Signed eval + docket publish demo.

Starts platform-ops/gateway/runtime/platform-api (18401-18404), exports the golden
cases, runs docket-evalkit against the live platform-api, verifies the attestation
and (if DOCKET_URL + DOCKET_API_KEY are set) seeds docket catalogs, calls
POST /v1/agents/{agent}/publish and checks resolve.

    DOCKET_URL=http://127.0.0.1:8199 DOCKET_API_KEY=... \\
      .venv/bin/python scripts/eval_publish_demo.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent-catalog"))

from agent_catalog.evals import export_evals  # noqa: E402
from agent_catalog.package import load_package  # noqa: E402

AGENT = "claim-triage"
TENANT = "denizbank"
SUITE = "claim-triage-v1"


def _start(args, env, log):
    return subprocess.Popen(args, cwd=str(ROOT), env=env, stdout=open(log, "w", encoding="utf-8"), stderr=subprocess.STDOUT)


def _wait(url):
    for _ in range(100):
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("service not ready: " + url)


def _seed_docket(base, key, pkg):
    headers = {"Authorization": f"Bearer {key}"}
    calls = [
        ("PUT", f"/v1/catalogs/teams/{pkg['owner']}?tenant={TENANT}",
         {"on_call": f"{pkg['owner']}@denizbank.local", "allowed_scopes": ["cards:read", "claims:read"]}),
        ("PUT", f"/v1/catalogs/models/{urllib.parse.quote(pkg['model'], safe='')}?tenant={TENANT}",
         {"provider": "internal", "note": "Kurum ici model", "version": "2026-09", "released_at": "2026-09-01"}),
        ("PUT", f"/v1/catalogs/tools/card.ekstre_getir?tenant={TENANT}",
         {"owner": pkg["owner"], "description": "Ekstre borcu okuma", "kind": "read",
          "data_class": "confidential", "production": False, "version": pkg["version"], "required_scopes": ["cards:read"]}),
        ("PUT", f"/v1/catalogs/tools/kb.search?tenant={TENANT}",
         {"owner": pkg["owner"], "description": "Kural arama", "kind": "read",
          "data_class": "internal", "production": True, "version": pkg["version"], "required_scopes": ["claims:read"]}),
        ("PUT", f"/v1/catalogs/skills/{pkg['skills'][0]['name']}?tenant={TENANT}",
         {"owner": pkg["owner"], "description": "Ekstre okuma becerisi", "required_scopes": ["cards:read"]}),
    ]
    for method, path, body in calls:
        res = httpx.request(method, base.rstrip("/") + path, json=body, headers=headers, timeout=10)
        if res.status_code != 200:
            raise RuntimeError(f"catalog seed failed {path}: {res.status_code} {res.text[:200]}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="aplat-eval-"))
    py = sys.executable
    base_env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(ROOT / d) for d in ["platform-ops", "agent-catalog", "agent-gateway", "agent-runtime", "platform-api"]),
    }
    procs = []
    try:
        specs = [
            ("ops", "platform_ops.app:app", 18404, {"PLATFORM_OPS_DB": str(tmp / "ops.db")}),
            ("gateway", "agent_gateway.app:app", 18402, {"GATEWAY_DB": str(tmp / "gateway.db"), "MODEL_MODE": "stub"}),
            ("runtime", "agent_runtime.app:app", 18403,
             {"RUNTIME_DB": str(tmp / "runtime.db"), "GATEWAY_URL": "http://127.0.0.1:18402", "OPS_URL": "http://127.0.0.1:18404"}),
        ]
        for name, app, port, extra in specs:
            procs.append(_start([py, "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                                 {**base_env, **extra}, tmp / f"{name}.log"))
        for port in (18402, 18403, 18404):
            _wait(f"http://127.0.0.1:{port}/healthz")

        docket_url = os.environ.get("DOCKET_URL", "")
        docket_key = os.environ.get("DOCKET_API_KEY", "")
        api_env = {
            **base_env, "PLATFORM_API_DB": str(tmp / "api.db"), "RUNTIME_URL": "http://127.0.0.1:18403",
            "OPS_URL": "http://127.0.0.1:18404", "GATEWAY_URL": "http://127.0.0.1:18402",
            "CATALOG_DIR": str(ROOT / "agent-catalog"),
        }
        if docket_url and docket_key:
            api_env.update({"DOCKET_URL": docket_url, "DOCKET_API_KEY": docket_key, "DOCKET_TENANT": TENANT, "DOCKET_ENV": "pilot"})
        procs.append(_start([py, "-m", "uvicorn", "platform_api.app:app", "--host", "127.0.0.1", "--port", "18401", "--log-level", "warning"],
                             api_env, tmp / "api.log"))
        _wait("http://127.0.0.1:18401/healthz")

        sign_key = os.environ.get("EVAL_SIGN_KEY", "local-eval-key")
        export_path = tmp / "cases.jsonl"
        result_path = tmp / "eval.json"
        pkg = load_package(ROOT / "agent-catalog" / "agents", AGENT)
        export_evals(pkg, export_path)
        cli = Path(py).parent / "docket-evalkit"
        env = {**base_env, "REGISTRY_EVAL_KEY": sign_key, "PLATFORM_API_URL": "http://127.0.0.1:18401"}
        run = subprocess.run(
            [str(cli), "run", "--dataset", str(export_path), "--target", "agent_catalog.eval_target:run",
            "--harness-version", "docket-evalkit-0.1.4", "--suite", SUITE, "--out", str(result_path),
            "--package-digest", pkg["package_digest"],
            "--sign-key-env", "REGISTRY_EVAL_KEY"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
        )
        print(run.stdout.strip())
        if run.returncode != 0:
            print(run.stderr.strip(), file=sys.stderr)
            return 1
        from docket.eval_attestation import verify_attestation
        from docket.signers import HmacSigner
        evidence = json.loads(result_path.read_text(encoding="utf-8"))
        verify_attestation(evidence, HmacSigner(sign_key), required=True)
        print(f"attestation verified · cases {evidence['total_cases']} · rate {evidence['success_rate']}")
        if float(evidence["success_rate"]) < 1.0:
            print("eval failed: not all golden cases passed", file=sys.stderr)
            return 1

        summary = {"dataset_hash": evidence["dataset_hash"], "success_rate": evidence["success_rate"],
                   "total_cases": evidence["total_cases"], "harness": evidence["harness_version"],
                   "signed": "attestation" in evidence}
        if docket_url and docket_key:
            _seed_docket(docket_url, docket_key, pkg)
            res = httpx.post("http://127.0.0.1:18401/v1/agents/" + AGENT + "/publish",
                             json={"eval_result": evidence, "git_commit": os.environ.get("GIT_COMMIT", "local"),
                                   "promote": True, "env": "pilot", "region": "default"}, timeout=30)
            summary["publish_status"] = res.status_code
            summary["publish"] = res.json()
            if res.status_code == 200:
                r = httpx.get(docket_url.rstrip("/") + f"/v1/agents/{TENANT}/{AGENT}/resolve",
                              params={"env": "pilot"}, headers={"Authorization": f"Bearer {docket_key}"}, timeout=10)
                summary["resolve"] = {"status": r.status_code, "version": r.json().get("version") if r.status_code == 200 else None}
            print("PUBLISH_OK " + json.dumps(summary, ensure_ascii=False))
            ok = res.status_code == 200 and summary.get("resolve", {}).get("status") == 200
            return 0 if ok else 1

        print("EVIDENCE_OK " + json.dumps(summary, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print("FAILED:", type(exc).__name__, exc)
        return 1
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
