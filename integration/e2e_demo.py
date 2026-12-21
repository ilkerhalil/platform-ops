#!/usr/bin/env python3
"""End-to-end stage-1 demo: console -> platform-api -> runtime -> gateway -> ops.

Starts five local processes on 18400-18404 with throwaway SQLite files, runs two
tasks (allowed read / denied write), checks trace, cost, masking and idempotency.
Run with:  .venv/bin/python scripts/e2e_demo.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def start(args: list[str], env: dict[str, str], log: Path) -> subprocess.Popen:
    f = open(log, "w", encoding="utf-8")
    return subprocess.Popen(args, cwd=str(ROOT), env=env, stdout=f, stderr=subprocess.STDOUT)


def wait(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=1.0).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"service did not become ready: {url}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="agent-platform-e2e-"))
    py = sys.executable
    base_env = {**os.environ}
    base_env["PYTHONPATH"] = os.pathsep.join(
        str(ROOT / d) for d in ["platform-ops", "agent-catalog", "agent-gateway", "agent-runtime", "platform-api"]
    )
    envs = {
        "ops": {**base_env, "PLATFORM_OPS_DB": str(tmp / "ops.db")},
        "gateway": {**base_env, "GATEWAY_DB": str(tmp / "gateway.db"), "MODEL_MODE": "stub",
                    "PLATFORM_API_URL": "http://127.0.0.1:18401"},
        "runtime": {**base_env, "RUNTIME_DB": str(tmp / "runtime.db"), "GATEWAY_URL": "http://127.0.0.1:18402",
                    "OPS_URL": "http://127.0.0.1:18404", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:18404/v1/otel"},
        "api": {**base_env, "PLATFORM_API_DB": str(tmp / "api.db"), "RUNTIME_URL": "http://127.0.0.1:18403",
                "OPS_URL": "http://127.0.0.1:18404", "GATEWAY_URL": "http://127.0.0.1:18402",
                "CATALOG_DIR": str(ROOT / "agent-catalog")},
    }
    procs: dict[str, subprocess.Popen] = {}
    logs: dict[str, Path] = {}
    try:
        specs = [
            ("ops", [py, "-m", "uvicorn", "platform_ops.app:app", "--host", "127.0.0.1", "--port", "18404", "--log-level", "warning"]),
            ("gateway", [py, "-m", "uvicorn", "agent_gateway.app:app", "--host", "127.0.0.1", "--port", "18402", "--log-level", "warning"]),
            ("runtime", [py, "-m", "uvicorn", "agent_runtime.app:app", "--host", "127.0.0.1", "--port", "18403", "--log-level", "warning"]),
            ("api", [py, "-m", "uvicorn", "platform_api.app:app", "--host", "127.0.0.1", "--port", "18401", "--log-level", "warning"]),
            ("console", [py, str(ROOT / "agent-console" / "serve.py"), "--port", "18400"]),
        ]
        for name, args in specs:
            log = tmp / f"{name}.log"
            logs[name] = log
            procs[name] = start(args, envs.get(name, base_env), log)
        for port in (18401, 18402, 18403, 18404):
            wait(f"http://127.0.0.1:{port}/healthz")
        wait("http://127.0.0.1:18400/", timeout=10)

        api = "http://127.0.0.1:18401"

        def run_task(request_no: str, text: str, session_id: str | None = None) -> dict:
            payload = {
                "request_no": request_no, "agent": "claim-triage", "input": text,
                "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
            }
            if session_id:
                payload["session_id"] = session_id
            res = httpx.post(f"{api}/v1/tasks", json=payload, timeout=10)
            assert res.status_code in (200, 201), (res.status_code, res.text)
            task = res.json()
            for _ in range(150):
                cur = httpx.get(f"{api}/v1/tasks/{task['task_id']}", timeout=5).json()
                if cur["status"] in {"tamamlandi", "basarisiz", "durduruldu", "iptal_edildi", "onay_bekliyor"}:
                    return cur
                time.sleep(0.1)
            raise AssertionError("task did not finish: " + json.dumps(cur, ensure_ascii=False))

        # 1) allowed read: masked answer through the gateway
        ok = run_task("demo-ekstre", "Kartımın ekstre borcu ne kadar?", session_id="e2e-session")
        assert ok["status"] == "tamamlandi", ok
        assert "12.450 TL" in (ok["result"] or "") and "28 Aralık" in (ok["result"] or ""), ok
        assert "0000 0000 0000 4821" not in json.dumps(ok, ensure_ascii=False)
        assert "0555 000 00 00" not in json.dumps(ok, ensure_ascii=False)
        assert ok["cost_usd"] > 0, ok

        # idempotency: same request_no returns same task, no second run
        replay = httpx.post(f"{api}/v1/tasks", json={
            "request_no": "demo-ekstre", "agent": "claim-triage", "input": "Kartımın ekstre borcu ne kadar?",
            "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
        }, timeout=10)
        assert replay.status_code == 200 and replay.json()["task_id"] == ok["task_id"]
        assert replay.json()["replayed"] is True

        # 1b) session/memory persistence: second run in the same session sees prior turn; memory API
        second = run_task("demo-ekstre-2", "Kartımın ekstre borcu ne kadar?", session_id="e2e-session")
        assert second["status"] == "tamamlandi" and second["session_id"] == "e2e-session", second
        session_state = httpx.get("http://127.0.0.1:18403/v1/sessions/e2e-session", timeout=5).json()
        assert session_state["agents"][0]["messages_count"] == 4, session_state
        put_mem = httpx.put("http://127.0.0.1:18403/v1/sessions/e2e-session/memory", json={
            "agent": "claim-triage", "key": "ton", "value": "kısa"}, timeout=5)
        assert put_mem.status_code == 200, put_mem.text
        assert httpx.get("http://127.0.0.1:18403/v1/sessions/e2e-session/memory",
                         params={"agent": "claim-triage"}, timeout=5).json()["memory"][0]["value"] == "kısa"

        # 2) disallowed write: rule 1 denies the tool; model answers it cannot
        denied = run_task("demo-limit", "Kart limitimi 200.000 TL yap")
        assert denied["status"] == "tamamlandi", denied
        assert "yapamam" in (denied["result"] or "").lower(), denied
        ops_run = httpx.get("http://127.0.0.1:18404/v1/runs/" + ok["trace_id"], timeout=5).json()
        spans = ops_run["spans"]
        names = [s["name"] for s in spans]
        assert "model.complete" in names and "tool.card.ekstre_getir" in names and "agent.run" in names
        assert not any("0000 0000 0000 4821" in json.dumps(s, ensure_ascii=False) for s in spans)
        assert any(s["name"] == "tool.card.ekstre_getir" and s["attributes"].get("decision") == "allow" for s in spans)

        denied_run = httpx.get("http://127.0.0.1:18404/v1/runs/" + denied["trace_id"], timeout=5).json()
        denied_tool = next(s for s in denied_run["spans"] if s["name"] == "tool.card.limit_artir")
        assert denied_tool["attributes"]["decision"] == "deny" and denied_tool["attributes"]["rule"] == "1"

        # 3) approval: risk-2 write pauses, human approves, runtime resumes with one-time grant
        pending = httpx.post(f"{api}/v1/tasks", json={
            "request_no": "demo-taksit", "agent": "claim-taksit", "input": "Bu harcamayı 6 taksite böl",
            "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
        }, timeout=10).json()
        for _ in range(150):
            cur = httpx.get(f"{api}/v1/tasks/{pending['task_id']}", timeout=5).json()
            if cur["status"] == "onay_bekliyor":
                break
            time.sleep(0.1)
        assert cur["status"] == "onay_bekliyor", cur
        assert cur["approval"]["tool"] == "card.taksitlendir"
        approved = httpx.post(f"{api}/v1/tasks/{pending['task_id']}/approve", json={"approver": "ayse"}, timeout=10)
        assert approved.status_code == 200, approved.text
        for _ in range(150):
            final = httpx.get(f"{api}/v1/tasks/{pending['task_id']}", timeout=5).json()
            if final["status"] == "tamamlandi":
                break
            time.sleep(0.1)
        assert final["status"] == "tamamlandi", final
        assert "2.000 TL" in (final["result"] or ""), final

        # 4) deny path + trace endpoint for the console
        denied_pending = httpx.post(f"{api}/v1/tasks", json={
            "request_no": "demo-red", "agent": "claim-taksit", "input": "Bu harcamayı 6 taksite böl",
            "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
        }, timeout=10).json()
        for _ in range(150):
            cur2 = httpx.get(f"{api}/v1/tasks/{denied_pending['task_id']}", timeout=5).json()
            if cur2["status"] == "onay_bekliyor":
                break
            time.sleep(0.1)
        rejected = httpx.post(f"{api}/v1/tasks/{denied_pending['task_id']}/deny",
                              json={"approver": "ayse", "reason": "yetersiz"}, timeout=10)
        assert rejected.status_code == 200 and rejected.json()["status"] == "reddedildi", rejected.text
        trace = httpx.get(f"{api}/v1/tasks/{ok['task_id']}/trace", timeout=5).json()
        assert trace["available"] and any(s["name"] == "agent.run" for s in trace["spans"])

        # 5) A2A: coordinator calls claim-triage through agent.peer_call; parent trace lists child
        a2a_task = httpx.post(f"{api}/v1/tasks", json={
            "request_no": "demo-a2a", "agent": "claim-coordinator",
            "input": "Ekstre borcunu uzmana danış", "caller": {"type": "employee", "id": "ayse"},
            "environment": "pilot",
        }, timeout=10).json()
        for _ in range(200):
            a2a_final = httpx.get(f"{api}/v1/tasks/{a2a_task['task_id']}", timeout=5).json()
            if a2a_final["status"] == "tamamlandi":
                break
            time.sleep(0.1)
        assert a2a_final["status"] == "tamamlandi", a2a_final
        assert "Uzman yanıtı:" in (a2a_final["result"] or "") and "12.450 TL" in (a2a_final["result"] or ""), a2a_final
        a2a_trace = httpx.get(f"{api}/v1/tasks/{a2a_task['task_id']}/trace", timeout=5).json()
        assert len(a2a_trace.get("children") or []) == 1, a2a_trace
        child = a2a_trace["children"][0]
        assert child["agent"] == "claim-triage" and child["parent_trace_id"] == a2a_task["trace_id"]
        assert child["chain"] == ["claim-coordinator", "claim-triage"]

        # 5b) flow: claim-triage -> claim-taksit sequential flow, children under the flow trace
        flow_task = httpx.post(f"{api}/v1/flows/claim-flow/run", json={
            "request_no": "demo-flow", "input": "Kartımın ekstre borcu ne kadar?",
            "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
        }, timeout=10)
        assert flow_task.status_code == 202, flow_task.text
        flow_id = flow_task.json()["task_id"]
        for _ in range(250):
            flow_final = httpx.get(f"{api}/v1/tasks/{flow_id}", timeout=5).json()
            if flow_final["status"] in {"tamamlandi", "basarisiz", "iptal_edildi"}:
                break
            time.sleep(0.1)
        assert flow_final["status"] == "tamamlandi", flow_final
        assert [s["id"] for s in flow_final["flow_steps"]] == ["triage", "taksit"]
        assert all(s["status"] == "tamamlandi" for s in flow_final["flow_steps"]), flow_final
        assert "12.450 TL" in (flow_final["result"] or ""), flow_final
        flow_trace = httpx.get(f"{api}/v1/tasks/{flow_id}/trace", timeout=5).json()
        assert len(flow_trace.get("children") or []) == 2, flow_trace
        assert all(c["spans"] for c in flow_trace["children"]), flow_trace

        # 5c) parallel flow: two branches run concurrently, then merge step
        par_task = httpx.post(f"{api}/v1/flows/claim-parallel-flow/run", json={
            "request_no": "demo-parallel", "input": "Kartımın ekstre borcu ne kadar?",
            "caller": {"type": "employee", "id": "ayse"}, "environment": "pilot",
        }, timeout=10)
        assert par_task.status_code == 202, par_task.text
        par_id = par_task.json()["task_id"]
        for _ in range(250):
            par_final = httpx.get(f"{api}/v1/tasks/{par_id}", timeout=5).json()
            if par_final["status"] in {"tamamlandi", "basarisiz", "iptal_edildi"}:
                break
            time.sleep(0.1)
        assert par_final["status"] == "tamamlandi", par_final
        assert [s["id"] for s in par_final["flow_steps"]] == ["triage", "taksit", "merge"]
        assert all(s["status"] == "tamamlandi" for s in par_final["flow_steps"]), par_final
        assert "12.450 TL" in (par_final["result"] or ""), par_final
        par_trace = httpx.get(f"{api}/v1/tasks/{par_id}/trace", timeout=5).json()
        assert len(par_trace.get("children") or []) == 3, par_trace

        # 6) live eval loop: golden cases through the live API, pass/fail report
        live = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "live_eval.py"), "--api", api,
             "--catalog", str(ROOT / "agent-catalog" / "agents"), "--agent", "claim-triage",
             "--out", str(tmp / "live-eval.json")], capture_output=True, text=True, timeout=60,
        )
        assert live.returncode == 0 and live.stdout.startswith("LIVE_EVAL OK"), live.stdout + live.stderr
        live_report = json.loads((tmp / "live-eval.json").read_text(encoding="utf-8"))
        assert live_report["passed"] == 3 and live_report["total"] == 3

        sys.path.insert(0, str(ROOT / "platform-ops"))
        from platform_ops.backup import drill as backup_drill
        backup = backup_drill(tmp, tmp / "backup-drill")

        console_html = httpx.get("http://127.0.0.1:18400/", timeout=5)
        assert console_html.status_code == 200 and "Agent Console" in console_html.text

        summary = {
            "ok_task": {"trace_id": ok["trace_id"], "status": ok["status"], "result": ok["result"],
                        "cost_usd": ok["cost_usd"], "span_count": len(spans)},
            "denied_task": {"trace_id": denied["trace_id"], "status": denied["status"], "result": denied["result"],
                            "gate_rule": denied_tool["attributes"]["rule"]},
            "approval": {"trace_id": final["trace_id"], "status": final["status"], "result": final["result"]},
            "deny": {"trace_id": rejected.json()["trace_id"], "status": rejected.json()["status"]},
            "trace": {"spans": len(trace["spans"]), "cost_usd": trace.get("cost_usd")},
            "a2a": {"trace_id": a2a_final["trace_id"], "result": a2a_final["result"],
                    "child_trace_id": child["trace_id"], "chain": child["chain"]},
            "flow": {"trace_id": flow_final["trace_id"], "result": flow_final["result"],
                     "steps": [s["id"] + ":" + s["status"] for s in flow_final["flow_steps"]],
                     "children": len(flow_trace["children"])},
            "parallel_flow": {"trace_id": par_final["trace_id"],
                              "steps": [s["id"] + ":" + s["status"] for s in par_final["flow_steps"]],
                              "result": par_final["result"],
                              "children": len(par_trace["children"])},
            "session": {"id": "e2e-session", "messages": 4, "memory_key": "ton"},
            "backup_restore": {"databases": backup["backup"]["databases"], "integrity": backup["restore"]["integrity"]},
            "live_eval": {"passed": live_report["passed"], "total": live_report["total"],
                          "success_rate": live_report["success_rate"]},
            "console": "http://127.0.0.1:18400/?api=http://127.0.0.1:18401",
            "services": {k: p.pid for k, p in procs.items()},
        }
        print("E2E_OK " + json.dumps(summary, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print("E2E_FAILED:", type(exc).__name__, exc)
        for name, log in logs.items():
            if log.exists():
                text = log.read_text(encoding="utf-8", errors="replace")[-1200:]
                if text.strip():
                    print(f"--- {name} log tail ---\n{text}")
        return 1
    finally:
        for proc in procs.values():
            proc.terminate()
        for proc in procs.values():
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        if os.environ.get("E2E_KEEP"):
            print("E2E_KEEP", tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
