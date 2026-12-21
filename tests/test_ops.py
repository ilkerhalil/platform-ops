from __future__ import annotations

import json
from pathlib import Path

import jsonschema
from fastapi.testclient import TestClient

from platform_ops.app import app

ROOT = Path(__file__).resolve().parents[1]


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPS_DB", str(tmp_path / "ops.db"))
    return TestClient(app)


def test_run_trace_timeline_and_cost(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    run = {
        "trace_id": "tkp_1",
        "request_id": "req-1",
        "agent": "claim-triage",
        "version": "1.0.0",
        "package_digest": "sha256:" + "a" * 64,
        "environment": "pilot",
        "on_behalf": {"type": "employee", "id": "ayse"},
        "chain": ["claim-triage"],
        "tainted": False,
        "status": "calisiyor",
    }
    assert client.post("/v1/runs", json=run).status_code == 201
    spans = {
        "trace_id": "tkp_1",
        "spans": [
            {"span_id": "s1", "name": "model.complete", "kind": "model", "start_ns": 1_000, "end_ns": 3_000,
             "attributes": {"prompt_tokens": 1000, "completion_tokens": 500}},
            {"span_id": "s2", "parent_span_id": "s1", "name": "tool.card.ekstre_getir", "kind": "tool",
             "start_ns": 3_100, "end_ns": 4_600, "attributes": {"tool": "card.ekstre_getir"}},
        ],
    }
    assert client.post("/v1/traces/spans", json=spans).status_code == 202
    out = client.get("/v1/runs/tkp_1").json()
    assert [s["name"] for s in out["spans"]] == ["model.complete", "tool.card.ekstre_getir"]
    assert out["duration_ms"] == 0.004
    assert out["tokens"] == {"prompt": 1000, "completion": 500, "total": 1500}
    assert out["cost_usd"] > 0

    status = client.post("/v1/runs/tkp_1:status", json={"status": "tamamlandi"}).json()
    assert status["status"] == "tamamlandi"
    assert client.get("/v1/runs/missing").status_code == 404
    jsonschema.validate(run, json.loads((ROOT / "contracts" / "run.schema.json").read_text()))


def test_cost_groups_by_agent(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    for agent, trace in [("a", "t1"), ("b", "t2")]:
        client.post("/v1/runs", json={"trace_id": trace, "agent": agent, "version": "1", "package_digest": "sha256:" + "b" * 64,
                                      "environment": "pilot", "on_behalf": {}, "chain": [agent], "status": "tamamlandi"})
        client.post("/v1/traces/spans", json={"trace_id": trace, "spans": [
            {"span_id": "m", "name": "model", "kind": "model", "start_ns": 1, "end_ns": 2,
             "attributes": {"prompt_tokens": 100, "completion_tokens": 10}}]})
    out = client.get("/v1/cost?agent=a").json()
    assert "a" in out["agents"] and "b" not in out["agents"]
    schema = json.loads((ROOT / "contracts" / "approval.schema.json").read_text())
    jsonschema.validate({"approval_id": "apr_1", "trace_id": "tkp_1", "tool": "email.send",
                         "args_digest": "sha256:" + "c" * 64, "approved_by": "ayse",
                         "single_use": True, "expires_at": "2026-12-21T10:15:00+00:00"}, schema)
