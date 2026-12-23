"""Prepare Elasticsearch and Kibana for the agent traces. Safe to run again. Standard library only.

    ELASTIC_URL=https://... KIBANA_URL=https://... ELASTIC_ADMIN_AUTHORIZATION="ApiKey ..." \
        python3 setup.py

| Variable | |
|---|---|
| ELASTIC_TRACES_INDEX | the data stream, default traces-agents.otel-default |
| ELASTIC_RETENTION_DAYS | default 30 |
| ELASTIC_CA_FILE | CA of an internal certificate |
| KIBANA_URL | unset: no saved objects and no role for people |
"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
BUILT_IN = "traces-otel@template"  # Elasticsearch's own template for OpenTelemetry spans


class Client:
    def __init__(self, url: str, authorization: str, ca_file: str = "") -> None:
        self.url, self.authorization = url.rstrip("/"), authorization
        self.context = ssl.create_default_context(cafile=ca_file or None)

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        content_type: str = "application/json",
        ok: tuple[int, ...] = (),
    ) -> Any:
        """The reply, or None for a status in `ok`; any other error ends the script."""
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Authorization": self.authorization, "Content-Type": content_type}
        request = urllib.request.Request(
            self.url + path, data, headers | {"kbn-xsrf": "setup"}, method=method
        )
        try:
            with urllib.request.urlopen(request, context=self.context, timeout=60) as reply:
                return json.loads(reply.read() or b"{}")
        except urllib.error.HTTPError as exc:
            if exc.code in ok:
                return None
            raise SystemExit(f"{method} {path}: {exc.code} {exc.read()[:500]!r}") from None


def role(index: str, *privileges: str) -> dict[str, Any]:
    return {"indices": [{"names": [index], "privileges": list(privileges)}]}


def setup_elasticsearch(elastic: Client, index: str, days: int) -> None:
    hot = {"actions": {"rollover": {"max_age": "1d", "max_primary_shard_size": "30gb"}}}
    delete = {"min_age": f"{days}d", "actions": {"delete": {}}}
    elastic.call(
        "PUT", "/_ilm/policy/agent-traces", {"policy": {"phases": {"hot": hot, "delete": delete}}}
    )
    # A template of our own for our stream only: the built-in one plus the retention. It does not
    # change what happens to other OpenTelemetry data of the same cluster.
    found = elastic.call("GET", f"/_index_template/{BUILT_IN}")["index_templates"]
    template = found[0]["index_template"]
    for key in ("created_date", "created_date_millis", "modified_date", "modified_date_millis"):
        template.pop(key, None)
    template.pop("_meta", None)
    template.pop("version", None)
    template["index_patterns"] = [index]
    template["priority"] = template.get("priority", 100) + 100
    settings = template.setdefault("template", {}).setdefault("settings", {})
    settings["index.lifecycle.name"] = "agent-traces"
    settings["index.lifecycle.prefer_ilm"] = True
    elastic.call("PUT", f"/_index_template/agent-traces-{index}", template)
    elastic.call("PUT", f"/_data_stream/{index}", ok=(400,))  # 400: it exists
    elastic.call("PUT", f"/{index}/_settings", {"index.lifecycle.name": "agent-traces"})
    # The Collector may only add spans; trace-reader may only read them.
    elastic.call(
        "PUT", "/_security/role/agent-trace-writer", role(index, "auto_configure", "create_doc")
    )
    elastic.call("PUT", "/_security/role/agent-trace-reader", role(index, "read"))


def setup_kibana(kibana: Client, index: str) -> None:
    """The saved objects, and the role of the people who look at them."""
    kibana.call(
        "PUT",
        "/api/security/role/agent-trace-viewer",
        {
            "elasticsearch": role(index, "read", "view_index_metadata"),
            "kibana": [
                {
                    "feature": {"discover_v2": ["read"], "dashboard_v2": ["read"]},
                    "spaces": ["default"],
                }
            ],
        },
    )
    objects = (HERE / "kibana.ndjson").read_text().replace("__TRACES_INDEX__", index)
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="kibana.ndjson"\r\n'
        f"Content-Type: application/ndjson\r\n\r\n{objects}\r\n--{boundary}--\r\n"
    ).encode()
    reply = kibana.call(
        "POST",
        "/api/saved_objects/_import?overwrite=true",
        body,
        f"multipart/form-data; boundary={boundary}",
    )
    if not reply["success"]:
        raise SystemExit(f"Kibana refused the saved objects: {reply.get('errors')}")


def main() -> None:
    env = os.environ
    ca_file = env.get("ELASTIC_CA_FILE", "")
    authorization = env["ELASTIC_ADMIN_AUTHORIZATION"]
    index = env.get("ELASTIC_TRACES_INDEX") or "traces-agents.otel-default"
    days = int(env.get("ELASTIC_RETENTION_DAYS") or 30)
    setup_elasticsearch(Client(env["ELASTIC_URL"], authorization, ca_file), index, days)
    print(f"ok: {index}, kept {days} days, roles agent-trace-writer and agent-trace-reader")
    if env.get("KIBANA_URL"):
        setup_kibana(Client(env["KIBANA_URL"], authorization, ca_file), index)
        print("ok: Kibana data view, dashboard and role agent-trace-viewer")


if __name__ == "__main__":
    sys.exit(main())
