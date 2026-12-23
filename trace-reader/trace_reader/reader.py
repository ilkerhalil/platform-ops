"""The one core behind the command line, the HTTP API and the MCP tools."""

import asyncio
import re
from typing import Any

import httpx

from trace_reader import digest, render
from trace_reader.auth import Principal
from trace_reader.content import ContentDenied, ContentError, ContentStore
from trace_reader.digest import Step
from trace_reader.errors import ReaderError
from trace_reader.source import TraceSource

MAX_READ_STEPS = 200
_RUN_ID = re.compile(r"run_[0-9a-f]{32}")
_PARTS = (
    ("input", "gen_ai.input.messages_ref"),
    ("output", "gen_ai.output.messages_ref"),
    ("arguments", "gen_ai.tool.call.arguments_ref"),
    ("result", "gen_ai.tool.call.result_ref"),
)
_NO_PERMISSION = "içerik okuma izni yok (content_reader rolü gerekli)"
_NO_STORE = "içerik deposu ayarlanmamış"


class TraceReader:
    def __init__(
        self, source: TraceSource, platform_url: str, content: ContentStore | None
    ) -> None:
        self._source = source
        self._content = content
        self._platform = httpx.AsyncClient(base_url=platform_url, timeout=10.0)

    async def _run(self, run_id: str, caller: Principal) -> dict[str, Any]:
        """platform-api says whose run it is; a span cannot."""
        missing = ReaderError(404, "not_found", "Çalışma bulunamadı.")
        if not _RUN_ID.fullmatch(run_id):
            raise missing
        try:
            reply = await self._platform.get(
                f"/v1/runs/{run_id}", headers={"Authorization": f"Bearer {caller.token}"}
            )
            if reply.status_code == 404:
                raise missing
            if reply.status_code in (401, 403):
                raise ReaderError(reply.status_code, "forbidden", "platform-api izin vermedi.")
            reply.raise_for_status()
            run: dict[str, Any] = reply.json()
            if run["tenant"] != caller.tenant or run["run_id"] != run_id:
                raise missing
            if not re.fullmatch(r"[0-9a-f]{32}", run["trace_id"]):
                raise ValueError("trace_id")
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise ReaderError(503, "run_state_unknown", "platform-api yanıt vermiyor.") from exc
        return run

    async def _steps(self, run_id: str, caller: Principal) -> tuple[dict[str, Any], list[Step]]:
        run = await self._run(run_id, caller)
        spans = await self._source.spans(run["trace_id"])
        return run, digest.build_steps(spans, run_id, caller.tenant)

    def _store(self, caller: Principal) -> ContentStore:
        if "content_reader" not in caller.roles:
            raise ContentDenied(_NO_PERMISSION)
        if self._content is None:
            raise ContentError(_NO_STORE)
        return self._content

    async def _read(
        self, step: Step, attribute: str, run_id: str, caller: Principal, reason: str
    ) -> list[Any] | None:
        ref = step.span.attributes.get(attribute)
        if ref is None:
            return None
        return await self._store(caller).read(str(ref), run_id, caller.token, reason)

    async def _load_tool_content(
        self, steps: list[Step], run_id: str, caller: Principal
    ) -> list[str]:
        """Arguments and results are what the repeat and empty-result rules look at."""
        calls = [s for s in steps if s.operation == "execute_tool"]
        gate = asyncio.Semaphore(8)
        problems: dict[str, None] = {}

        async def load(step: Step) -> None:
            values: list[list[Any] | None] = []
            for attribute in ("gen_ai.tool.call.arguments_ref", "gen_ai.tool.call.result_ref"):
                try:
                    async with gate:
                        values.append(
                            await self._read(step, attribute, run_id, caller, "trace-digest")
                        )
                except ContentError as exc:
                    problems[str(exc)] = None
                    values.append(None)
            digest.set_content(step, values[0], values[1])

        try:
            self._store(caller)
        except ContentError as exc:
            problems[str(exc)] = None
        else:
            await asyncio.gather(*(load(s) for s in calls[:MAX_READ_STEPS]))
        if len(calls) > MAX_READ_STEPS:
            problems[f"yalnız ilk {MAX_READ_STEPS} araç adımının içeriği okundu"] = None
        unchecked = any(s.span.attributes.get(a) for s in calls for _, a in _PARTS)
        if not problems or not unchecked:
            return []
        return [f"tekrar ve boş sonuç kuralları eksik uygulandı: {p}" for p in problems]

    async def digest(self, run_id: str, caller: Principal) -> str:
        """Levels one and two: the card and the step list."""
        run, steps = await self._steps(run_id, caller)
        notes = await self._load_tool_content(steps, run_id, caller)
        if not steps:
            notes.append("trace henüz yok ya da boş")
        digest.mark(steps)
        return render.fence(f"{render.card(run, steps, notes)}\n\n{render.step_list(steps)}")

    async def step(self, run_id: str, number: int, caller: Principal) -> str:
        """Level three: the content of one step."""
        _, steps = await self._steps(run_id, caller)
        if not 1 <= number <= len(steps):
            raise ReaderError(404, "step_not_found", f"Adım yok: {number}")
        step = steps[number - 1]
        lines = [f"Adım {number}: {step.operation} {render.clean(step.name)}"]
        found = False
        for name, attribute in _PARTS:
            try:
                items = await self._read(step, attribute, run_id, caller, "trace-step")
                if items is None:
                    continue
                found = True
                previous, unchanged = 0, 0
                if name == "input":
                    previous, unchanged = await self._history(steps, step, items, run_id, caller)
                ref = str(step.span.attributes[attribute])
                lines.append(render.part(name, ref, items, unchanged, previous))
            except ContentDenied as exc:
                raise ReaderError(403, "forbidden", str(exc).capitalize() + ".") from exc
            except ContentError as exc:
                found = True
                lines.append(f"--- {name}: {exc}")
        if not found:
            lines.append("Bu adım için içerik yok: trace'te içerik adresi bulunmuyor.")
        return render.fence("\n".join(lines))

    async def _history(
        self, steps: list[Step], step: Step, items: list[Any], run_id: str, caller: Principal
    ) -> tuple[int, int]:
        """How many leading messages the previous model call already had."""
        earlier = [
            s
            for s in steps[: step.number - 1]
            if s.operation == "chat" and "gen_ai.input.messages_ref" in s.span.attributes
        ]
        if not earlier:
            return 0, 0
        try:
            before = await self._read(
                earlier[-1], "gen_ai.input.messages_ref", run_id, caller, "trace-step"
            )
        except ContentError:
            return 0, 0
        same = 0
        for old, new in zip(before or [], items, strict=False):
            if old != new:
                break
            same += 1
        return earlier[-1].number, same
