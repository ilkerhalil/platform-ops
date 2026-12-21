# Integration scripts (workspace-level)

These scripts start the stage-1 platform from a workspace checkout that contains the six
repos (`platform-ops`, `agent-catalog`, `agent-gateway`, `agent-runtime`, `platform-api`,
`agent-console`) as sibling directories, e.g. `~/projects/agent-platform`.

```bash
python platform-ops/integration/e2e_demo.py          # 5 services + allowed/denied task checks
python platform-ops/integration/run_local.py         # interactive :8400-:8404
DOCKET_URL=http://127.0.0.1:8199 DOCKET_API_KEY=... \
  python platform-ops/integration/eval_publish_demo.py   # signed evalkit + publish to docket
```

They read the sibling directories through the workspace root (two parents above this folder).
Per-repo tests run standalone: `cd <repo> && pytest -q` after `pip install -e ".[dev]"`
(`platform-api` needs `agent-catalog` installed from the sibling checkout first).
