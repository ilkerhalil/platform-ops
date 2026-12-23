"""Acceptance: in ten broken runs the card and the step list alone name the failing step."""

import asyncio
import re

import httpx
import pytest
from conftest import AUTHORIZATION, INDEX, Backend, token
from scenarios import BROKEN, HEALTHY, LONG_RESULT, Scenario

from trace_reader.errors import ReaderError
from trace_reader.source import ElasticSource


def get(api: str, path: str, **who: object) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token(**who)}"}  # type: ignore[arg-type]
    return httpx.get(f"{api}{path}", headers=headers, timeout=30)


def digest(api: str, scenario: Scenario, **who: object) -> str:
    reply = get(api, f"/v1/runs/{scenario.run_id}/digest", **who)
    assert reply.status_code == 200, reply.text
    return str(reply.json()["text"])


def marked(text: str) -> list[int]:
    """The step numbers a reader of the list would suspect."""
    numbers: list[int] = []
    for line in text.splitlines():
        match = re.match(r"(\d+)\. .*!! ", line)
        if match:
            group = re.search(r"\(adımlar ([\d,]+)\)", line)
            numbers += map(int, group[1].split(",")) if group else [int(match[1])]
    return sorted(numbers)


def line(text: str, number: int) -> str:
    return next(row for row in text.splitlines() if row.startswith(f"{number}. "))


def test_there_are_ten_different_broken_runs() -> None:
    assert len({s.key for s in BROKEN}) == 10


@pytest.mark.parametrize("scenario", BROKEN, ids=lambda s: s.key)
def test_first_two_levels_name_the_failing_step(
    api: str, backend: Backend, scenario: Scenario
) -> None:
    text = digest(api, scenario)
    assert marked(text) == scenario.expected, text


@pytest.mark.parametrize(
    ("key", "step", "name", "reason"),
    [
        ("tool-error", 5, "policy.get", "hata upstream_503"),
        ("model-error", 4, "local-model", "hata context_length_exceeded"),
        ("denied", 5, "payment.create", "ret kural 3"),
        ("repeated", 3, "kb.search", "4 kez tekrar"),
        ("empty-result", 5, "policy.get", "boş sonuç"),
        ("slow", 7, "kb.search", "alışılmadık süre"),
        ("unused", 5, "policy.get", "sonuç kullanılmadı"),
        ("gateway-denial", 3, "claim.update", "ret kural 2"),
        ("frozen", 5, "claim.update", "hata agent_frozen"),
        ("budget", 1, "claim-triage", "hata budget_exceeded"),
    ],
)
def test_line_says_what_is_wrong(
    api: str, backend: Backend, key: str, step: int, name: str, reason: str
) -> None:
    row = line(digest(api, next(s for s in BROKEN if s.key == key)), step)
    assert name in row and reason in row, row


def test_healthy_run_has_nothing_marked(api: str, backend: Backend) -> None:
    text = digest(api, HEALTHY)
    assert marked(text) == []
    assert "İlk hata: yok" in text and "Ret kararları: yok" in text and "Not:" not in text


def test_card(api: str, backend: Backend) -> None:
    text = digest(api, next(s for s in BROKEN if s.key == "denied"))
    assert "Sonuç: completed" in text
    assert "Maliyet: 0.0123 USD" in text
    assert "Adım sayısı: 6" in text
    assert "İlk hata: adım 5 (payment.create: ret kural 3)" in text
    assert "Ret kararları: adım 5 (payment.create)" in text
    assert re.search(r"Süre: \d+\.\d sn", text)


def test_same_call_is_one_line_with_its_count(api: str, backend: Backend) -> None:
    text = digest(api, next(s for s in BROKEN if s.key == "repeated"))
    assert len([row for row in text.splitlines() if "araç kb.search" in row]) == 1
    assert "x4 (adımlar 3,5,7,9)" in text


def test_content_reads_use_the_callers_token_and_say_why(api: str, backend: Backend) -> None:
    digest(api, HEALTHY)
    assert backend.reads
    assert {reason for _, _, reason in backend.reads} == {"trace-digest"}
    assert all(ref.endswith(("arguments", "result")) for ref, _, _ in backend.reads)
    assert all(bearer.startswith("Bearer ey") for _, bearer, _ in backend.reads)


def test_no_content_role_still_gives_the_digest_and_says_so(api: str, backend: Backend) -> None:
    repeated = next(s for s in BROKEN if s.key == "repeated")
    text = digest(api, repeated, roles=("viewer",))
    assert "content_reader" in text and marked(text) == []
    assert backend.reads == []


def test_content_store_down(api: str, backend: Backend) -> None:
    backend.down.add("content")
    text = digest(api, next(s for s in BROKEN if s.key == "tool-error"))
    assert "içerik deposu yanıt vermiyor" in text and marked(text) == [5]


def test_step_content(api: str, backend: Backend) -> None:
    empty = next(s for s in BROKEN if s.key == "empty-result")
    text = get(api, f"/v1/runs/{empty.run_id}/steps/5").json()["text"]
    assert "Adım 5: execute_tool policy.get" in text
    assert "--- arguments" in text and "--- result" in text and "[1] []" in text
    assert {reason for _, _, reason in backend.reads} == {"trace-step"}


def test_step_hides_the_history_already_seen(api: str, backend: Backend) -> None:
    text = get(api, f"/v1/runs/{LONG_RESULT.run_id}/steps/4").json()["text"]
    assert "(adım 2 ile aynı ilk 2 mesaj gösterilmedi)" in text
    assert "mesaj 3" in text and "Hasar dosyalarını" not in text


def test_long_result_keeps_head_tail_and_address(api: str, backend: Backend) -> None:
    text = get(api, f"/v1/runs/{LONG_RESULT.run_id}/steps/3").json()["text"]
    ref = f"content://{LONG_RESULT.run_id}/s2/result"
    assert "[1] BAŞx x" in text and "x SON" in text
    assert f"karakter atlandı, tamamı: {ref}" in text
    assert len(text) < 3000


@pytest.mark.parametrize(("number", "status"), [(0, 404), (99, 404)])
def test_unknown_step(api: str, backend: Backend, number: int, status: int) -> None:
    assert get(api, f"/v1/runs/{HEALTHY.run_id}/steps/{number}").status_code == status


def test_step_without_the_role_is_refused(api: str, backend: Backend) -> None:
    reply = get(api, f"/v1/runs/{HEALTHY.run_id}/steps/3", roles=("developer",))
    assert reply.status_code == 403 and "content_reader" in reply.json()["error"]["message"]
    assert backend.reads == []


@pytest.mark.parametrize("part", ["platform", "elastic"])
def test_source_or_owner_unknown_is_503(api: str, backend: Backend, part: str) -> None:
    backend.down.add(part)
    assert get(api, f"/v1/runs/{HEALTHY.run_id}/digest").status_code == 503


def test_a_trace_longer_than_one_page_is_read_whole(backend: Backend) -> None:
    source = ElasticSource(backend.url, AUTHORIZATION, INDEX, page=3)
    spans = asyncio.run(source.spans(LONG_RESULT.trace_id))
    assert len({span.span_id for span in spans}) == len(LONG_RESULT.spans) > 3
    assert [span.start for span in spans] == sorted(span.start for span in spans)
    assert backend.searches == len(LONG_RESULT.spans) // 3 + 1


def test_elasticsearch_down_says_so() -> None:
    source = ElasticSource("http://127.0.0.1:1", AUTHORIZATION, INDEX)
    with pytest.raises(ReaderError, match="Elasticsearch") as failed:
        asyncio.run(source.spans(HEALTHY.trace_id))
    assert failed.value.status == 503
