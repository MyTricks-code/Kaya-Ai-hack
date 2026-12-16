
from __future__ import annotations

import asyncio
import os
import shlex
import re
import time
from collections import deque
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google.adk.agents import Agent, ParallelAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import FunctionTool

AGENT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

MODEL = os.getenv("MODEL", "openrouter/nvidia/nemotron-3.5-lightning:free")
MAX_STORED_PER_SERVICE = int(os.getenv("MONITOR_MAX_ANOMALIES", "40"))
MAX_REPORT_ITEMS = int(os.getenv("MONITOR_MAX_REPORT_ITEMS", "15"))

SERVICE_REGEX_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "fatal_crash",
        "critical",
        re.compile(
            r"\b(FATAL|CRITICAL|PANIC|panic:|Traceback \(most recent call last\)|Segmentation fault|UnhandledPromiseRejection|out of memory)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "network_or_timeout",
        "high",
        re.compile(
            r"\b(ECONNREFUSED|ECONNRESET|ETIMEDOUT|EHOSTUNREACH|ENOTFOUND|connection refused|connection reset|timed? ?out|no such host|upstream error|bad gateway|service unavailable)\b|\b50[234]\b",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_or_access",
        "high",
        re.compile(
            r"\b(unauthorized|forbidden|permission denied|access denied|invalid token|auth(?:entication|orization)? failed)\b|\b(401|403)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "resource_or_io",
        "high",
        re.compile(
            r"\b(no space left on device|too many open files|deadlock|lock timeout|disk full|quota exceeded|pool exhausted)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "service_error",
        "medium",
        re.compile(
            r"\b(ERROR|ERR|EXCEPTION|FAILED|FAILURE|UNHEALTHY)\b",
            re.IGNORECASE,
        ),
    ),
)


def parse_service_streams() -> dict[str, list[str]]:
    streams: dict[str, list[str]] = {}

    explicit_raw = os.getenv("MONITOR_SERVICE_STREAMS", "").strip()
    if explicit_raw:
        for entry in explicit_raw.split(";"):
            entry = entry.strip()
            if "=" not in entry:
                continue
            svc, cmd_str = entry.split("=", 1)
            svc = svc.strip()
            parts = shlex.split(cmd_str.strip())
            if svc and parts:
                streams[svc] = parts

    containers_raw = os.getenv("MONITOR_CONTAINERS", "").strip()
    cmd_template = os.getenv(
        "MONITOR_STREAM_CMD",
        "docker logs -f --since 0s --timestamps {target}",
    ).strip()

    if containers_raw:
        for entry in containers_raw.split(","):
            name = entry.strip()
            if not name or name in streams:
                continue
            rendered = cmd_template.format(target=name, service=name)
            parts = shlex.split(rendered)
            if parts:
                streams[name] = parts

    return streams


def match_service_log_line(line: str) -> dict[str, Any] | None:
    cleaned = line.strip()
    if not cleaned:
        return None
    for category, severity, pattern in SERVICE_REGEX_RULES:
        if pattern.search(cleaned):
            return {
                "seen_at": time.time(),
                "severity": severity,
                "category": category,
                "line": cleaned[:220],
            }
    return None


class MultiServiceLiveMonitor:
    """Streams live logs from multiple services concurrently using non-blocking subprocesses."""

    def __init__(self, service_cmds: dict[str, list[str]]) -> None:
        self.service_cmds = service_cmds
        self._buffers: dict[str, deque[dict[str, Any]]] = {
            svc: deque(maxlen=MAX_STORED_PER_SERVICE) for svc in service_cmds
        }
        self._dropped: dict[str, int] = {svc: 0 for svc in service_cmds}
        self._event_ids: dict[str, int] = {svc: 0 for svc in service_cmds}
        self._running: dict[str, bool] = {svc: False for svc in service_cmds}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    async def _watch_service(self, service: str, cmd: list[str]) -> None:
        self._running[service] = True
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            assert proc.stdout is not None
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                hit = match_service_log_line(line)
                if hit is None:
                    self._dropped[service] += 1
                else:
                    self._event_ids[service] += 1
                    self._buffers[service].append({
                        **hit,
                        "event_id": self._event_ids[service],
                    })
        except asyncio.CancelledError:
            raise
        finally:
            self._running[service] = False

    async def start_all(self) -> None:
        for svc, cmd in self.service_cmds.items():
            task = self._tasks.get(svc)
            if task is None or task.done():
                self._tasks[svc] = asyncio.create_task(self._watch_service(svc, cmd))

    def snapshot(self, service: str, limit: int = MAX_REPORT_ITEMS) -> dict[str, Any]:
        safe_limit = max(1, min(int(limit), MAX_REPORT_ITEMS))
        events = list(self._buffers.get(service, ()))[-safe_limit:]
        by_cat: dict[str, int] = {}
        for ev in events:
            by_cat[ev["category"]] = by_cat.get(ev["category"], 0) + 1
        return {
            "service": service,
            "stream_running": self._running.get(service, False),
            "lines_dropped_by_regex": self._dropped.get(service, 0),
            "categories": by_cat,
            "anomalies": events,
        }


SERVICE_STREAMS = parse_service_streams()
multi_monitor = MultiServiceLiveMonitor(SERVICE_STREAMS)


async def read_service_live_logs(
    service_name: str,
    limit: int = MAX_REPORT_ITEMS,
) -> dict[str, Any]:
    """Starts concurrent live log streams across services and returns regex-filtered anomalies."""
    await multi_monitor.start_all()
    return multi_monitor.snapshot(service=service_name, limit=limit)


def _safe_id(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]", "_", name.strip()) or "svc"


def build_service_agent(service_name: str) -> Agent:
    sid = _safe_id(service_name)
    return Agent(
        name=f"ServiceStream_{sid}",
        model=LiteLlm(model=MODEL),
        description=f"Reads live regex-filtered logs for service `{service_name}`.",
        instruction=(
            f"Call `read_service_live_logs` once for service_name='{service_name}'. "
            "Do not output raw non-matching log lines. Report only detected anomalies and severity."
        ),
        tools=[FunctionTool(read_service_live_logs)],
        output_key=f"service_logs_{sid}",
    )


monitor_parallel = ParallelAgent(
    name="Monitor",
    description="Concurrently reads live log streams across multiple services with regex filtering.",
    sub_agents=[build_service_agent(svc) for svc in SERVICE_STREAMS],
)

root_agent = monitor_parallel
