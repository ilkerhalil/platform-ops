"""Kubernetes AgentSandbox operator drill on a kind cluster.

Builds the operator + runtime + gateway images, loads them into `kind-aplat` (creating the
cluster if absent), applies the CRD/RBAC/operator manifests, creates an AgentSandbox CR,
waits for `status.phase=Ready`, runs a task inside the hardened pod with `kubectl exec`,
proves external egress is blocked, checks the Pod securityContext, deletes the CR and
verifies ownerReference garbage collection. Prints `K8S_OK <json>`.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
K8S = ROOT / "agent-runtime" / "k8s"
CLUSTER = "aplat"
NAMESPACE = "aplat-sandbox"


def sh(*args: str, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), input=input_text, capture_output=True, text=True, check=check)


def ensure_image(tag: str, context: Path, always: bool = False) -> None:
    if always or sh("docker", "image", "inspect", tag, check=False).returncode != 0:
        sh("docker", "build", "-q", "-t", tag, str(context))


def kubectl(*args: str, input_text: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return sh("kubectl", "--context", f"kind-{CLUSTER}", *args, input_text=input_text, check=check)


def ensure_cluster() -> None:
    clusters = sh("kind", "get", "clusters", check=False).stdout.split()
    if CLUSTER not in clusters:
        sh("kind", "create", "cluster", "--name", CLUSTER, "--wait", "120s")


def wait_phase(name: str, wanted: str, timeout: float = 120) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        res = kubectl("-n", NAMESPACE, "get", "agentsandbox", name, "-o", "json", check=False)
        if res.returncode == 0:
            last = json.loads(res.stdout)
            phase = (last.get("status") or {}).get("phase")
            if phase == wanted:
                return last["status"]
            if phase in {"Failed", "Expired"}:
                raise RuntimeError(f"sandbox {name} reached {phase}: {last.get('status')}")
        time.sleep(0.5)
    raise RuntimeError(f"sandbox {name} did not reach {wanted}: {last.get('status')}")


def main() -> int:
    ensure_cluster()

    ensure_image("aplat-runtime:local", ROOT / "agent-runtime", always=True)
    ensure_image("aplat-gateway:local", ROOT / "agent-gateway", always=True)
    sh("docker", "build", "-q", "-f", str(K8S / "Dockerfile"), "-t", "aplat-operator:local", str(ROOT / "agent-runtime"))
    sh("kind", "load", "docker-image", "aplat-runtime:local", "aplat-gateway:local", "aplat-operator:local",
       "--name", CLUSTER)

    kubectl("apply", "-f", str(K8S / "crd.yaml"))
    kubectl("wait", "--for=condition=established", "crd/agentsandboxes.platform.aplat.local", "--timeout=60s")
    kubectl("apply", "-f", str(K8S / "rbac.yaml"))
    kubectl("apply", "-f", str(K8S / "operator.yaml"))
    kubectl("-n", "aplat-operator", "rollout", "restart", "deployment/aplat-operator")
    kubectl("-n", "aplat-operator", "rollout", "status", "deployment/aplat-operator", "--timeout=120s")

    name = f"k8s-demo-{int(time.time())}"
    trace = f"tkp_k8s_{name[-6:]}"
    manifest = (K8S / "examples" / "sandbox.yaml").read_text(encoding="utf-8")
    manifest = manifest.replace("name: demo-sandbox", f"name: {name}").replace("tkp_k8s_demo", trace)
    kubectl("apply", "-f", "-", input_text=manifest)
    try:
        status = wait_phase(name, "Ready")
        pod = status["podName"]
        pod_json = json.loads(kubectl("-n", NAMESPACE, "get", "pod", pod, "-o", "json").stdout)
        spec = pod_json["spec"]
        containers = {c["name"]: c for c in spec["containers"]}
        assert spec.get("automountServiceAccountToken") is False
        assert spec["securityContext"]["runAsNonRoot"] is True
        for container in containers.values():
            sc = container["securityContext"]
            assert sc.get("allowPrivilegeEscalation") is False and sc.get("readOnlyRootFilesystem") is True
            assert sc.get("runAsNonRoot") is True and sc.get("capabilities", {}).get("drop") == ["ALL"]
        policies = json.loads(kubectl("-n", NAMESPACE, "get", "networkpolicy", "-o", "json").stdout)["items"]
        assert any(p["metadata"]["name"] == f"{name}-egress" for p in policies)
        claim = spec["volumes"][0]["persistentVolumeClaim"]["claimName"]
        pvc = json.loads(kubectl("-n", NAMESPACE, "get", "pvc", claim, "-o", "json").stdout)
        assert pvc["status"]["phase"] == "Bound", pvc.get("status")

        health = kubectl("-n", NAMESPACE, "exec", pod, "-c", "runtime", "--", "python", "-c",
                         "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:8403/healthz',timeout=3).status)").stdout.strip()
        assert health == "200"
        session = f"k8s-session-{name[-6:]}"

        def runtime_run(trace_id: str, input_text: str) -> dict:
            inner = f"""
import json,time,urllib.request
payload = {{
  "trace_id": "{trace_id}", "agent": "claim-triage", "version": "1.0.0",
  "package_digest": "sha256:" + "a"*64,
  "manifest": {{"agent":"claim-triage","version":"1.0.0","risk_level":0,"model":"kurum-ici-llm@2026-09","tools":["card.ekstre_getir","kb.search"],"allowed_callers":["platform-api"]}},
  "prompt": "Kart ekstre sorguları için kısa ve net yanıt ver.",
  "input": {json.dumps(input_text)}, "environment": "pilot",
  "user": {{"type":"employee","id":"ayse"}}, "chain":["claim-triage"], "session_id": "{session}"
}}
req=urllib.request.Request("http://127.0.0.1:8403/v1/runs", data=json.dumps(payload).encode(), headers={{"Content-Type":"application/json"}}, method="POST")
r=urllib.request.urlopen(req,timeout=10); assert r.status in (200,201,202), r.status
for _ in range(100):
    cur=json.loads(urllib.request.urlopen("http://127.0.0.1:8403/v1/runs/{trace_id}",timeout=5).read())
    if cur.get("status") != "calisiyor": break
    time.sleep(0.1)
print(json.dumps(cur, ensure_ascii=False))
"""
            ran = kubectl("-n", NAMESPACE, "exec", "-i", pod, "-c", "runtime", "--", "python", "-", input_text=inner)
            return json.loads(ran.stdout.strip().splitlines()[-1])

        def runtime_session() -> dict:
            code = ("import json,urllib.request;print(json.dumps(json.loads("
                    f"urllib.request.urlopen('http://127.0.0.1:8403/v1/sessions/{session}',timeout=3).read())))")
            out = kubectl("-n", NAMESPACE, "exec", pod, "-c", "runtime", "--", "python", "-c", code).stdout
            return json.loads(out.strip().splitlines()[-1])

        final = runtime_run(trace, "Kartımın ekstre borcu ne kadar?")
        assert final["status"] == "tamamlandi" and "12.450 TL" in (final.get("result") or ""), final
        assert runtime_session()["agents"][0]["messages_count"] == 2

        # Trigger a Pod recreate (generation change) and prove the session survives on the PVC.
        old_uid = pod_json["metadata"]["uid"]
        kubectl("-n", NAMESPACE, "patch", "agentsandbox", name, "--type=merge",
                "-p", '{"spec":{"labels":{"memory":"recreate"}}}')
        recreated = None
        for _ in range(120):
            res = kubectl("-n", NAMESPACE, "get", "pod", pod, "-o", "json", check=False)
            if res.returncode == 0:
                candidate = json.loads(res.stdout)
                cstatus = candidate.get("status") or {}
                ready = all(c.get("ready") for c in (cstatus.get("containerStatuses") or []))
                if candidate["metadata"]["uid"] != old_uid and cstatus.get("phase") == "Running" and ready:
                    recreated = candidate
                    break
            time.sleep(0.5)
        if recreated is None:
            raise RuntimeError("sandbox pod was not recreated after spec change")
        wait_phase(name, "Ready")
        final2 = runtime_run(f"{trace}_2", "Peki son ödeme tarihi?")
        assert final2["status"] == "tamamlandi", final2
        session_state = runtime_session()
        assert session_state["agents"][0]["messages_count"] == 4, session_state

        # External egress must fail: deny-all-egress NetworkPolicy (kindnet enforces it).
        egress_ip = kubectl("-n", NAMESPACE, "exec", pod, "-c", "runtime", "--", "python", "-c",
                            "import urllib.request;urllib.request.urlopen('http://1.1.1.1',timeout=2);print('OK')", check=False)
        egress_dns = kubectl("-n", NAMESPACE, "exec", pod, "-c", "runtime", "--", "python", "-c",
                             "import urllib.request;urllib.request.urlopen('http://example.com',timeout=2);print('OK')", check=False)
        if egress_ip.returncode == 0 or egress_dns.returncode == 0:
            raise RuntimeError(f"egress unexpectedly allowed: ip={egress_ip.stdout} dns={egress_dns.stdout}")

        kubectl("-n", NAMESPACE, "delete", "agentsandbox", name)
        for _ in range(60):
            left = kubectl("-n", NAMESPACE, "get", "pod", pod, check=False)
            if left.returncode != 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"ownerReference GC left pod {pod} behind")
        for _ in range(60):
            left_pvc = kubectl("-n", NAMESPACE, "get", "pvc", claim, check=False)
            if left_pvc.returncode != 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"ownerReference GC left pvc {claim} behind")
        summary = {
            "cluster": f"kind-{CLUSTER}", "namespace": NAMESPACE, "pod": pod, "phase": status["phase"],
            "security": "restricted", "egress_blocked": True, "gc_deleted_pod": True,
            "persistence": {"pvc": claim, "session": session, "messages_after_recreate": 4},
            "run": {"trace_id": final["trace_id"], "status": final["status"], "result": final["result"],
                    "steps": final.get("steps")},
        }
        print("K8S_OK " + json.dumps(summary, ensure_ascii=False))
        return 0
    finally:
        kubectl("-n", NAMESPACE, "delete", "agentsandbox", name, check=False)


if __name__ == "__main__":
    sys.exit(main())
