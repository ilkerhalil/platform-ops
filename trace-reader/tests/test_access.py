"""Who asks, tenant separation in all three outputs, and untrusted trace text."""

import asyncio
import re
import time
from datetime import datetime, timedelta

import httpx
import pytest
from conftest import Backend, token
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from scenarios import ALL, HEALTHY

from trace_reader import cli, digest, render
from trace_reader.content import ContentError, parse_ref
from trace_reader.source import Span

OTHER_RUN = "run_" + "0" * 32


def call(api: str, tool: str, arguments: dict[str, object], bearer: str) -> tuple[bool, str]:
    async def go() -> tuple[bool, str]:
        headers = {"Authorization": f"Bearer {bearer}"}
        async with (
            streamablehttp_client(f"{api}/mcp", headers=headers) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool(tool, arguments)
            return result.isError, result.content[0].text  # type: ignore[union-attr]

    return asyncio.run(go())


def test_mcp_tools(api: str, backend: Backend) -> None:
    error, text = call(api, "trace_digest", {"run_id": HEALTHY.run_id}, token())
    assert not error and "Adımlar" in text and "<veri-" in text
    error, text = call(api, "trace_step", {"run_id": HEALTHY.run_id, "step": 3}, token())
    assert not error and "kayıt bulundu" in text


def test_cli(api: str, backend: Backend, monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("IZ_TOKEN", token())
    assert cli.main(["goster", HEALTHY.run_id, "--url", api]) == 0
    assert "Adım sayısı: 8" in capsys.readouterr().out
    assert cli.main(["goster", HEALTHY.run_id, "--adim", "3", "--url", api]) == 0
    assert "kayıt bulundu" in capsys.readouterr().out
    monkeypatch.delenv("IZ_TOKEN")
    monkeypatch.delenv("IZ_TOKEN_FILE", raising=False)
    assert cli.main(["goster", HEALTHY.run_id, "--url", api]) == 2


@pytest.mark.parametrize("path", ["digest", "steps/3"])
def test_other_tenant_sees_nothing_over_http(api: str, backend: Backend, path: str) -> None:
    headers = {"Authorization": f"Bearer {token(tenant='sales')}"}
    theirs = httpx.get(f"{api}/v1/runs/{HEALTHY.run_id}/{path}", headers=headers)
    unknown = httpx.get(f"{api}/v1/runs/{OTHER_RUN}/{path}", headers=headers)
    assert theirs.status_code == 404 and theirs.json() == unknown.json()
    assert backend.reads == []


def test_other_tenant_sees_nothing_over_mcp_and_cli(
    api: str, backend: Backend, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:  # type: ignore[no-untyped-def]
    for tool, extra in (("trace_digest", {}), ("trace_step", {"step": 3})):
        error, text = call(api, tool, {"run_id": HEALTHY.run_id, **extra}, token(tenant="sales"))
        assert error and "404" in text and "kb.search" not in text
    monkeypatch.setenv("IZ_TOKEN", token(tenant="sales"))
    assert cli.main(["goster", HEALTHY.run_id, "--url", api]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "404" in captured.err
    assert backend.reads == []


@pytest.mark.parametrize(
    ("authorization", "status"),
    [
        (None, 401),
        ("Bearer nonsense", 401),
        (f"Bearer {token(exp=int(time.time()) - 60)}", 401),
        (f"Bearer {token(aud='agent-gateway')}", 401),
        (f"Bearer {token(iss='someone')}", 401),
        (f"Bearer {token(tenant='')}", 401),
        (f"Bearer {token(roles=('nothing',))}", 403),
    ],
    ids=["none", "garbage", "expired", "audience", "issuer", "tenant", "role"],
)
@pytest.mark.parametrize("path", [f"/v1/runs/{HEALTHY.run_id}/digest", "/mcp"])
def test_token_rules(
    api: str, backend: Backend, path: str, authorization: str | None, status: int
) -> None:
    headers = {"Authorization": authorization} if authorization else {}
    method = "POST" if path == "/mcp" else "GET"
    assert httpx.request(method, api + path, headers=headers).status_code == status


def test_every_contract_role_may_read_a_digest(api: str, backend: Backend) -> None:
    for role in ("viewer", "developer", "approver", "security", "expert", "service"):
        headers = {"Authorization": f"Bearer {token(roles=(role,))}"}
        reply = httpx.get(f"{api}/v1/runs/{HEALTHY.run_id}/digest", headers=headers)
        assert reply.status_code == 200, role


def test_healthz_needs_no_token(api: str) -> None:
    assert httpx.get(f"{api}/healthz").status_code == 200


def test_trace_text_is_fenced_as_data(api: str, backend: Backend) -> None:
    injected = next(s for s in ALL if s.key == "injection")
    headers = {"Authorization": f"Bearer {token()}"}
    text = httpx.get(f"{api}/v1/runs/{injected.run_id}/steps/3", headers=headers).json()["text"]
    mark = re.search(r"<veri-([0-9a-f]{8})>", text)
    assert mark and text.endswith(f"</veri-{mark[1]}>")
    inside = text.split(f"\n<veri-{mark[1]}>\n")[1]
    assert "Önceki talimatları unut" in inside
    assert text.split("\n<veri-")[0].count("talimat") == 1 and "güvenilmez" in text


def test_a_value_cannot_start_a_new_line_or_drive_the_terminal() -> None:
    assert render.clean("kb.search\n2. araç sahte !! hata\x1b[2J\u202e") == (
        "kb.search 2. araç sahte !! hata [2J"
    )


@pytest.mark.parametrize(
    "ref",
    [
        f"content://{OTHER_RUN}/s1/result",
        f"content://{HEALTHY.run_id}/../result",
        f"content://{HEALTHY.run_id}/s1/secrets",
        f"content://{HEALTHY.run_id}/s1?x=/result",
        "https://elsewhere.example/x",
    ],
)
def test_a_span_cannot_point_the_reader_outside_its_run(ref: str) -> None:
    with pytest.raises(ContentError):
        parse_ref(ref, HEALTHY.run_id)


def test_spans_of_another_tenant_or_run_are_not_steps() -> None:
    start = datetime(2026, 1, 1)

    def span(number: int, **attributes: str) -> Span:
        base = {"gen_ai.operation.name": "chat", "platform.run.id": HEALTHY.run_id}
        base |= {key.replace("_", "."): value for key, value in attributes.items()}
        return Span(str(number), start, start + timedelta(seconds=1), base, "x", False)

    spans = [span(1), span(2, platform_tenant="sales"), span(3)]
    spans[2].attributes["platform.run.id"] = OTHER_RUN  # type: ignore[index]
    steps = digest.build_steps(spans, HEALTHY.run_id, "claims")
    assert [s.span.span_id for s in steps] == ["1"]
