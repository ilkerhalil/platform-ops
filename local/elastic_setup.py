"""The local Elasticsearch: our passwords and users on top of deploy/elastic/setup.py."""

import os
import sys
import time
import urllib.error

sys.path.insert(0, "/deploy/elastic")
import setup  # type: ignore[import-not-found]  # noqa: E402

ADMIN = os.environ["ELASTIC_ADMIN_AUTHORIZATION"]
elastic = setup.Client(os.environ["ELASTIC_URL"], ADMIN)
kibana = setup.Client(os.environ["KIBANA_URL"], ADMIN)


def main() -> None:
    password = {"password": os.environ["KIBANA_SYSTEM_PASSWORD"]}
    elastic.call("POST", "/_security/user/kibana_system/_password", password)
    for _ in range(180):  # Kibana becomes ready only with that password
        try:
            kibana.call("GET", "/api/status")
            break
        except (OSError, urllib.error.URLError, SystemExit):
            time.sleep(2)
    setup.main()
    for user, role, password_name in (
        ("agent-collector", "agent-trace-writer", "COLLECTOR_PASSWORD"),
        ("agent-reader", "agent-trace-reader", "READER_PASSWORD"),
        ("viewer", "agent-trace-viewer", "VIEWER_PASSWORD"),
    ):
        body = {"password": os.environ[password_name], "roles": [role]}
        elastic.call("PUT", f"/_security/user/{user}", body)
    print("ok: local users")


main()
