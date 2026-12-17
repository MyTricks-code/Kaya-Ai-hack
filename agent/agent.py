from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import App
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools import FunctionTool
from google.genai import types

AGENT_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

from .monitor import monitor_parallel, multi_monitor, read_service_live_logs
from .rag_builder import root_agent as agent_a_subagent
from .log_analyzer import root_agent as log_analyzer_agent
from .editor import root_agent as editor_agent

MODEL = os.getenv("MODEL", "openrouter/nvidia/nemotron-3.5-lightning:free")
if not os.getenv("OPENROUTER_API_KEY"):
    raise ValueError(f"OPENROUTER_API_KEY missing in {AGENT_DIR / '.env'} or environment")

ALERT_DEBOUNCE_SEC = float(os.getenv("MONITOR_DEBOUNCE_SEC", "3.0"))
CACHE_MIN_TOKENS = int(os.getenv("ADK_CACHE_MIN_TOKENS", "1024"))
CACHE_TTL_SECONDS = int(os.getenv("ADK_CACHE_TTL_SEC", "900"))
CACHE_INTERVALS = int(os.getenv("ADK_CACHE_INTERVALS", "10"))


async def drain_service_anomalies(limit_per_service: int = 10) -> dict[str, Any]:
    """Starts live streams across configured services and returns bounded regex matches."""
    await multi_monitor.start_all()
    snapshots = {
        svc: multi_monitor.snapshot(service=svc, limit=limit_per_service)
        for svc in multi_monitor.service_cmds
    }
    return {"services": snapshots}


root_agent = Agent(
    name="MainCoordinator",
    model=LiteLlm(model=MODEL),
    description=(
        "Top-level coordinator that delegates live service monitoring to Monitor, "
        "uploaded log analysis to LogAnalysisAgent, and knowledge graph, policy, "
        "guardrail, and code-verification tasks to Rag_Builder."
    ),
    instruction=(
        "You are MainCoordinator.\n"
        "- For live anomaly checks across running services, call `drain_service_anomalies` "
        "or delegate to `Monitor`.\n"
        "- When users upload .log or .txt files and request log analysis, root-cause "
        "investigation, error extraction, or cross-file correlation, delegate to "
        "`LogAnalysisAgent`.\n"
        "- For knowledge graph construction, policies, guardrails, trade-offs, "
        "security rules, or code-change verification, delegate to `Rag_Builder`.\n"
        "- Do not send uploaded log-analysis tasks to Monitor; Monitor handles live services.\n"
        "- Keep responses concise, factual, and grounded in evidence.\n"
    ),
    tools=[FunctionTool(drain_service_anomalies), FunctionTool(read_service_live_logs)],
    sub_agents=[
        agent_a_subagent,
        monitor_parallel,
        log_analyzer_agent,
        editor_agent,
    ],
)

cache_config = ContextCacheConfig(
    min_tokens=CACHE_MIN_TOKENS,
    ttl_seconds=CACHE_TTL_SECONDS,
    cache_intervals=CACHE_INTERVALS,
    create_http_options=types.HttpOptions(timeout=10000),
)

# Export `app` so `adk web` and custom Runners use this explicit App + ContextCacheConfig
app = App(
    name="agent",
    root_agent=root_agent,
    context_cache_config=cache_config,
)


class DebouncedAlertRunner:
    """Batches new critical/high anomalies over a debounce window."""

    def __init__(
        self,
        invoke_coordinator: Callable[[list[dict[str, Any]]], Awaitable[str]],
        debounce_sec: float = ALERT_DEBOUNCE_SEC,
        on_alert_ready: Callable[[str, list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.invoke_coordinator = invoke_coordinator
        self.debounce_sec = debounce_sec
        self.on_alert_ready = on_alert_ready
        self._pending: list[dict[str, Any]] = []
        self._last_event_at: float | None = None
        self._last_event_ids: dict[str, int] = {}

    def enqueue(self, event: dict[str, Any]) -> None:
        if event.get("severity") not in ("critical", "high"):
            return

        service = event.get("service")
        event_id = event.get("event_id")

        if service is None or not isinstance(event_id, int):
            return

        last_id = self._last_event_ids.get(service, 0)
        if event_id <= last_id:
            return

        self._last_event_ids[service] = event_id
        self._pending.append(event)
        self._last_event_at = time.monotonic()

    async def flush_now(self) -> str | None:
        if not self._pending:
            return None

        batch = list(self._pending)
        self._pending.clear()
        self._last_event_at = None

        alert_text = await self.invoke_coordinator(batch)

        if self.on_alert_ready and alert_text:
            self.on_alert_ready(alert_text, batch)

        return alert_text

    async def run_loop(self, poll_interval: float = 0.5) -> None:
        await multi_monitor.start_all()

        while True:
            await asyncio.sleep(poll_interval)

            for svc in multi_monitor.service_cmds:
                snap = multi_monitor.snapshot(service=svc)

                for ev in snap.get("anomalies", []):
                    self.enqueue({"service": svc, **ev})

            if self._pending and self._last_event_at is not None:
                if time.monotonic() - self._last_event_at >= self.debounce_sec:
                    await self.flush_now()


async def create_proactive_monitor_runner(
    on_alert_ready: Callable[[str, list[dict[str, Any]]], None] | None = None,
    debounce_sec: float = ALERT_DEBOUNCE_SEC,
) -> DebouncedAlertRunner:
    """Creates an ADK Runner backed by the `App` (with `ContextCacheConfig`)."""
    user_id = "system_monitor"
    session_id = "proactive_alerts"

    session_service = InMemorySessionService()
    await session_service.create_session(
        app_name=app.name,
        user_id=user_id,
        session_id=session_id,
    )
    runner = Runner(
        app=app,
        session_service=session_service,
    )

    async def _invoke(batch: list[dict[str, Any]]) -> str:
        prompt = (
            "Debounced Monitor events received. State what happened and the required action "
            "clearly and concisely:\n"
            f"{json.dumps(batch, default=str)}"
        )
        content = types.Content(role="user", parts=[types.Part.from_text(text=prompt)])
        final_chunks: list[str] = []
        async for event in runner.run_async(
            user_id=user_id,
            session_id=session_id,
            new_message=content,
        ):
            if event.is_final_response() and event.content and event.content.parts:
                for part in event.content.parts:
                    if part.text:
                        final_chunks.append(part.text)
        return "\n".join(final_chunks).strip()

    def _default_sink(alert_text: str, _batch: list[dict[str, Any]]) -> None:
        print(f"\n[PROACTIVE ALERT]\n{alert_text}\n", flush=True)

    return DebouncedAlertRunner(
        invoke_coordinator=_invoke,
        debounce_sec=debounce_sec,
        on_alert_ready=on_alert_ready or _default_sink,
    )