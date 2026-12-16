
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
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
LIFECYCLE_POLL_SEC = max(
    0.5,
    float(os.getenv("MONITOR_LIFECYCLE_POLL_SEC", "1.0"))
)


SERVICE_REGEX_RULES = (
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
            parts = shlex.split(cmd_str.strip())

            if svc.strip() and parts:
                streams[svc.strip()] = parts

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

            parts = shlex.split(
                cmd_template.format(target=name, service=name)
            )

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
    """
    Monitors service logs and Docker lifecycle independently.

    Log streams are not used to determine whether a container is alive.
    Docker inspect is the source of truth for container state.
    """

    def __init__(self, service_cmds: dict[str, list[str]]) -> None:
        self.service_cmds = service_cmds

        self._buffers = {
            svc: deque(maxlen=MAX_STORED_PER_SERVICE)
            for svc in service_cmds
        }

        self._dropped = {
            svc: 0 for svc in service_cmds
        }

        self._event_ids = {
            svc: 0 for svc in service_cmds
        }

        self._running = {
            svc: False for svc in service_cmds
        }

        self._container_states: dict[str, dict[str, Any]] = {}

        self._tasks: dict[str, asyncio.Task] = {}
        self._lifecycle_tasks: dict[str, asyncio.Task] = {}

    def _record_event(
        self,
        service: str,
        event: dict[str, Any],
    ) -> None:
        self._event_ids[service] += 1

        self._buffers[service].append({
            **event,
            "event_id": self._event_ids[service],
            "seen_at": event.get("seen_at", time.time()),
        })

    async def _watch_service(
        self,
        service: str,
        cmd: list[str],
    ) -> None:
        proc = None

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )

            self._running[service] = True

            assert proc.stdout is not None

            while True:
                raw = await proc.stdout.readline()

                if not raw:
                    break

                line = raw.decode(
                    "utf-8",
                    errors="replace",
                )

                hit = match_service_log_line(line)

                if hit is None:
                    self._dropped[service] += 1
                else:
                    self._record_event(service, hit)

            await proc.wait()

        except asyncio.CancelledError:
            if proc and proc.returncode is None:
                proc.terminate()

                try:
                    await asyncio.wait_for(
                        proc.wait(),
                        timeout=2,
                    )
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()

            raise

        except Exception as exc:
            self._record_event(service, {
                "severity": "high",
                "category": "log_stream_error",
                "line": (
                    f"Could not read Docker logs: "
                    f"{type(exc).__name__}: {exc}"
                )[:220],
            })

        finally:
            self._running[service] = False

    async def _inspect_container(
        self,
        service: str,
    ) -> dict[str, Any]:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            "--format",
            "{{json .State}}",
            service,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = await proc.communicate()

        if proc.returncode != 0:
            raise RuntimeError(
                stderr.decode(
                    "utf-8",
                    errors="replace",
                ).strip()
                or f"docker inspect exited {proc.returncode}"
            )

        state = json.loads(
            stdout.decode(
                "utf-8",
                errors="replace",
            ).strip()
        )

        return {
            "status": state.get("Status", "unknown"),
            "running": bool(state.get("Running", False)),
            "exit_code": state.get("ExitCode"),
            "oom_killed": bool(state.get("OOMKilled", False)),
            "error": state.get("Error") or "",
            "started_at": state.get("StartedAt"),
            "finished_at": state.get("FinishedAt"),
        }

    async def _watch_container_lifecycle(
        self,
        service: str,
    ) -> None:
        previous: dict[str, Any] | None = None

        while True:
            try:
                current = await self._inspect_container(service)

                self._container_states[service] = current

                status = current["status"]

                if previous is None:

                    # Detect containers already stopped at startup.
                    if status in ("exited", "dead"):
                        self._record_event(service, {
                            "severity": "critical",
                            "category": "container_stopped",
                            "line": (
                                f"Container is {status} "
                                "when monitoring began."
                            ),
                            "container_state": current,
                        })

                elif (
                    status != previous["status"]
                    or current["running"] != previous["running"]
                ):

                    if status in ("exited", "dead"):
                        severity = "critical"
                        category = "container_stopped"

                        message = (
                            f"Container stopped. "
                            f"Status={status}, "
                            f"exit_code={current['exit_code']}, "
                            f"oom_killed={current['oom_killed']}."
                        )

                    elif status == "restarting":
                        severity = "high"
                        category = "container_restarting"
                        message = "Container entered restarting state."

                    elif (
                        current["running"]
                        and previous["status"] in (
                            "exited",
                            "dead",
                            "restarting",
                        )
                    ):
                        severity = "high"
                        category = "container_recovered"
                        message = "Container is running again."

                    else:
                        severity = "high"
                        category = "container_state_changed"

                        message = (
                            f"Container state changed: "
                            f"{previous['status']} -> {status}."
                        )

                    self._record_event(service, {
                        "severity": severity,
                        "category": category,
                        "line": message,
                        "container_state": current,
                    })

                previous = current

            except asyncio.CancelledError:
                raise

            except Exception as exc:
                self._container_states[service] = {
                    "status": "unknown",
                    "running": False,
                    "inspect_error": str(exc)[:220],
                }

                # Do not emit an error every polling cycle.
                if (
                    previous is not None
                    and previous.get("status") != "unknown"
                ):
                    self._record_event(service, {
                        "severity": "high",
                        "category": "container_inspect_error",
                        "line": (
                            f"Docker inspect failed: "
                            f"{type(exc).__name__}: {exc}"
                        )[:220],
                    })

                previous = {"status": "unknown"}

            await asyncio.sleep(LIFECYCLE_POLL_SEC)

    async def start_all(self) -> None:
        for svc, cmd in self.service_cmds.items():

            task = self._tasks.get(svc)

            if task is None or task.done():
                self._tasks[svc] = asyncio.create_task(
                    self._watch_service(svc, cmd)
                )

            lifecycle = self._lifecycle_tasks.get(svc)

            if lifecycle is None or lifecycle.done():
                self._lifecycle_tasks[svc] = asyncio.create_task(
                    self._watch_container_lifecycle(svc)
                )

    def snapshot(
        self,
        service: str,
        limit: int = MAX_REPORT_ITEMS,
    ) -> dict[str, Any]:

        safe_limit = max(
            1,
            min(int(limit), MAX_REPORT_ITEMS),
        )

        events = list(
            self._buffers.get(service, ())
        )[-safe_limit:]

        by_cat: dict[str, int] = {}

        for event in events:
            category = event["category"]

            by_cat[category] = (
                by_cat.get(category, 0) + 1
            )

        return {
            "service": service,
            "stream_running": self._running.get(
                service,
                False,
            ),
            "container_state": self._container_states.get(
                service,
                {"status": "not_checked"},
            ),
            "lines_dropped_by_regex": self._dropped.get(
                service,
                0,
            ),
            "categories": by_cat,
            "anomalies": events,
        }


SERVICE_STREAMS = parse_service_streams()

multi_monitor = MultiServiceLiveMonitor(
    SERVICE_STREAMS
)


async def read_service_live_logs(
    service_name: str,
    limit: int = MAX_REPORT_ITEMS,
) -> dict[str, Any]:

    await multi_monitor.start_all()

    # Wait briefly for the first Docker inspect result.
    for _ in range(10):
        if service_name in multi_monitor._container_states:
            break

        await asyncio.sleep(0.05)

    return multi_monitor.snapshot(
        service=service_name,
        limit=limit,
    )


def _safe_id(name: str) -> str:
    return (
        re.sub(r"[^a-zA-Z0-9_]", "_", name.strip())
        or "svc"
    )


def build_service_agent(service_name: str) -> Agent:
    sid = _safe_id(service_name)

    return Agent(
        name=f"ServiceStream_{sid}",
        model=LiteLlm(model=MODEL),
        description=(
            f"Reports live log anomalies and Docker lifecycle "
            f"state for {service_name}."
        ),
        instruction=(
            f"Call read_service_live_logs once for "
            f"service_name='{service_name}'. "
            "Report container_stopped, container_restarting, "
            "container_recovered, and container_inspect_error "
            "as operational alerts. A stopped log stream alone "
            "is not proof of a container crash. Use container_state "
            "and lifecycle events. Do not output raw non-matching "
            "log lines."
        ),
        tools=[
            FunctionTool(read_service_live_logs)
        ],
        output_key=f"service_logs_{sid}",
    )


monitor_parallel = ParallelAgent(
    name="Monitor",
    description=(
        "Monitors service logs and independently polls "
        "Docker container lifecycle state."
    ),
    sub_agents=[
        build_service_agent(svc)
        for svc in SERVICE_STREAMS
    ],
)

root_agent = monitor_parallel
