from __future__ import annotations

import asyncio
import json
import os
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from dotenv import load_dotenv
from google.adk.agents import Agent, ParallelAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import FunctionTool

AGENT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

MODEL = os.getenv("MODEL", "openrouter/nvidia/nemotron-3.5-lightning:free")

MAX_STORED_ANOMALIES_PER_CONTAINER = int(os.getenv("MONITOR_MAX_ANOMALIES", "40"))
MAX_CONTEXT_AGE_SECONDS = int(os.getenv("MONITOR_MAX_AGE_SEC", "300"))
MAX_REPORT_ITEMS = int(os.getenv("MONITOR_MAX_REPORT_ITEMS", "15"))
MAX_PUSH_QUEUE_SIZE = int(os.getenv("MONITOR_MAX_PUSH_QUEUE", "200"))

TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?")

REGEX_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "oom_or_kill",
        "critical",
        re.compile(
            r"\b(OOMKilled|Out of memory|Cannot allocate memory|Killed process|exit code 137|SIGKILL)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "crash_or_panic",
        "critical",
        re.compile(
            r"\b(panic:|fatal error:|Traceback \(most recent call last\)|Segmentation fault|UnhandledPromiseRejection|FATAL)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "network_or_upstream",
        "high",
        re.compile(
            r"\b(ECONNREFUSED|ECONNRESET|ETIMEDOUT|EHOSTUNREACH|ENOTFOUND|connection refused|connection reset|i/o timeout|no such host|bad gateway|service unavailable|gateway timeout)\b|\b50[234]\b",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_or_permission",
        "high",
        re.compile(
            r"\b(permission denied|operation not permitted|unauthorized|forbidden|invalid token|authentication failed)\b|\b(401|403)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "storage_or_resource",
        "high",
        re.compile(
            r"\b(no space left on device|read-only file system|too many open files|disk quota exceeded|deadlock|lock wait timeout)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "general_error",
        "medium",
        re.compile(
            r"\b(ERROR|ERR|EXCEPTION|FAILED|FAILURE|UNHEALTHY|TIMEOUT)\b",
            re.IGNORECASE,
        ),
    ),
)


def match_anomaly_line(line: str) -> dict[str, Any] | None:
    """Returns a compact anomaly record if a line matches any regex rule, else None."""
    cleaned = line.strip()
    if not cleaned:
        return None

    matched_category: str | None = None
    matched_severity: str | None = None

    for category, severity, pattern in REGEX_RULES:
        if pattern.search(cleaned):
            matched_category = category
            matched_severity = severity
            break

    if not matched_category or not matched_severity:
        return None

    ts_match = TIMESTAMP_RE.match(cleaned)
    return {
        "seen_at": time.time(),
        "log_ts": ts_match.group(0) if ts_match else None,
        "severity": matched_severity,
        "category": matched_category,
        "line": cleaned[:220],
    }


async def inspect_container_state(container: str) -> dict[str, Any]:
    """Read-only `docker inspect` check so abrupt kills / exits / pauses are visible."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "inspect",
            container,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
    except Exception as exc:
        return {"exists": False, "status": "inspect_error", "exit_code": None, "oom_killed": False, "error": str(exc)}

    if proc.returncode != 0:
        return {
            "exists": False,
            "status": "not_found",
            "exit_code": None,
            "oom_killed": False,
            "error": stderr.decode("utf-8", errors="replace").strip() or "inspect failed",
        }

    try:
        data = json.loads(stdout.decode("utf-8", errors="replace"))
        state = (data[0] or {}).get("State", {}) if data else {}
    except Exception as exc:
        return {"exists": False, "status": "parse_error", "exit_code": None, "oom_killed": False, "error": str(exc)}

    return {
        "exists": True,
        "status": state.get("Status", "unknown"),
        "running": bool(state.get("Running", False)),
        "paused": bool(state.get("Paused", False)),
        "exit_code": state.get("ExitCode"),
        "oom_killed": bool(state.get("OOMKilled", False)),
        "finished_at": state.get("FinishedAt"),
    }


class LiveLogStreamManager:
    """Manages `docker logs -f`, regex anomaly buffers, and push alerts to MainCoordinator."""

    def __init__(
        self,
        containers: list[str],
        on_push: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.containers = containers
        self._lock = threading.Lock()
        self._push_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=MAX_PUSH_QUEUE_SIZE)
        self._on_push = on_push
        self._events: dict[str, deque[dict[str, Any]]] = {
            c: deque(maxlen=MAX_STORED_ANOMALIES_PER_CONTAINER) for c in containers
        }
        self._last_state_sig: dict[str, tuple[Any, ...]] = {}
        self._stats: dict[str, dict[str, Any]] = {
            c: {
                "running": False,
                "lines_dropped_by_regex": 0,
                "anomalies_matched": 0,
                "last_error": None,
            }
            for c in containers
        }
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._state_watcher_task: asyncio.Task[None] | None = None
        self._started = False

    def set_push_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        with self._lock:
            self._on_push = callback

    def push_alert(self, payload: dict[str, Any]) -> None:
        """Pushes an anomaly or state-change event onto the push queue and fires callback."""
        event = {"pushed_at": time.time(), **payload}
        with self._lock:
            if self._push_queue.full():
                try:
                    self._push_queue.get_nowait()
                except queue.Empty:
                    pass
            self._push_queue.put_nowait(event)
            cb = self._on_push

        if cb is not None:
            try:
                cb(event)
            except Exception:
                pass

    def drain_pushed_alerts(self, max_items: int = 25) -> list[dict[str, Any]]:
        """Pops pending pushed alerts so MainCoordinator can consume and report them."""
        drained: list[dict[str, Any]] = []
        safe_max = max(1, min(int(max_items), MAX_PUSH_QUEUE_SIZE))
        with self._lock:
            while len(drained) < safe_max:
                try:
                    drained.append(self._push_queue.get_nowait())
                except queue.Empty:
                    break
        return drained

    def ensure_container(self, container: str) -> None:
        with self._lock:
            if container not in self._events:
                self._events[container] = deque(maxlen=MAX_STORED_ANOMALIES_PER_CONTAINER)
                self._stats[container] = {
                    "running": False,
                    "lines_dropped_by_regex": 0,
                    "anomalies_matched": 0,
                    "last_error": None,
                }

    async def _watch_container_states(self, interval_sec: float = 2.0) -> None:
        """Detects non-running/abruptly exited/killed/paused states and pushes alerts."""
        while True:
            for container in list(self.containers):
                st = await inspect_container_state(container)
                sig = (
                    st.get("exists"),
                    st.get("status"),
                    st.get("running"),
                    st.get("paused"),
                    st.get("exit_code"),
                    st.get("oom_killed"),
                )
                with self._lock:
                    prev_sig = self._last_state_sig.get(container)
                    self._last_state_sig[container] = sig

                if prev_sig != sig and (
                    not st.get("running")
                    or st.get("oom_killed")
                    or st.get("exit_code") not in (None, 0)
                ):
                    sev = "critical" if (st.get("oom_killed") or st.get("exit_code") == 137) else "high"
                    self.push_alert(
                        {
                            "kind": "container_state_change",
                            "container": container,
                            "severity": sev,
                            "state": st,
                        }
                    )
            await asyncio.sleep(interval_sec)

    async def _stream_container(self, container: str) -> None:
        self.ensure_container(container)
        cmd = ["docker", "logs", "-f", "--timestamps", "--since", "0s", container]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except Exception as exc:
            with self._lock:
                self._stats[container]["running"] = False
                self._stats[container]["last_error"] = str(exc)
            self.push_alert(
                {
                    "kind": "stream_error",
                    "container": container,
                    "severity": "high",
                    "error": str(exc),
                }
            )
            return

        with self._lock:
            self._stats[container]["running"] = True
            self._stats[container]["last_error"] = None

        assert proc.stdout is not None
        try:
            while True:
                raw_bytes = await proc.stdout.readline()
                if not raw_bytes:
                    break
                line = raw_bytes.decode("utf-8", errors="replace")
                anomaly = match_anomaly_line(line)
                with self._lock:
                    if anomaly is None:
                        self._stats[container]["lines_dropped_by_regex"] += 1
                    else:
                        self._stats[container]["anomalies_matched"] += 1
                        self._events[container].append(anomaly)

                if anomaly is not None:
                    self.push_alert(
                        {
                            "kind": "log_anomaly",
                            "container": container,
                            "severity": anomaly["severity"],
                            "category": anomaly["category"],
                            "log_ts": anomaly["log_ts"],
                            "line": anomaly["line"],
                        }
                    )
        except asyncio.CancelledError:
            try:
                proc.terminate()
                await proc.wait()
            except ProcessLookupError:
                pass
            raise
        except Exception as exc:
            with self._lock:
                self._stats[container]["last_error"] = str(exc)
            self.push_alert(
                {
                    "kind": "stream_error",
                    "container": container,
                    "severity": "high",
                    "error": str(exc),
                }
            )
        finally:
            with self._lock:
                self._stats[container]["running"] = False

    async def start_all(self) -> None:
        """Starts non-blocking `docker logs -f` and state watcher tasks for all containers."""
        if self._state_watcher_task is None or self._state_watcher_task.done():
            self._state_watcher_task = asyncio.create_task(self._watch_container_states())

        for c in self.containers:
            task = self._tasks.get(c)
            if task is None or task.done():
                self._tasks[c] = asyncio.create_task(self._stream_container(c))

        self._started = True

    def get_bounded_anomalies(
        self,
        container: str,
        max_age_sec: int = MAX_CONTEXT_AGE_SECONDS,
        limit: int = MAX_REPORT_ITEMS,
    ) -> dict[str, Any]:
        """Returns a strictly bounded regex-filtered anomaly digest for one container."""
        self.ensure_container(container)
        now = time.time()
        safe_max_age = max(10, min(int(max_age_sec), 3600))
        safe_limit = max(1, min(int(limit), MAX_REPORT_ITEMS))
        cutoff = now - safe_max_age

        with self._lock:
            buf = self._events[container]
            fresh = [ev for ev in buf if ev["seen_at"] >= cutoff]
            self._events[container] = deque(fresh, maxlen=MAX_STORED_ANOMALIES_PER_CONTAINER)
            stat = dict(self._stats[container])

        category_counts: dict[str, int] = {}
        severity_counts: dict[str, int] = {"critical": 0, "high": 0, "medium": 0}
        for ev in fresh:
            cat = ev["category"]
            sev = ev["severity"]
            category_counts[cat] = category_counts.get(cat, 0) + 1
            severity_counts[sev] = severity_counts.get(sev, 0) + 1

        trimmed = [
            {
                "log_ts": ev["log_ts"],
                "severity": ev["severity"],
                "category": ev["category"],
                "line": ev["line"],
            }
            for ev in fresh[-safe_limit:]
        ]

        return {
            "container": container,
            "stream_running": stat["running"],
            "stream_error": stat["last_error"],
            "lines_dropped_by_regex": stat["lines_dropped_by_regex"],
            "window_seconds": safe_max_age,
            "active_anomalies_in_window": len(fresh),
            "severity_counts": severity_counts,
            "categories": category_counts,
            "anomalies": trimmed,
        }


MONITOR_CONTAINERS = [
    c.strip()
    for c in os.getenv("MONITOR_CONTAINERS", "app,worker,db,redis").split(",")
    if c.strip()
]

stream_manager = LiveLogStreamManager(MONITOR_CONTAINERS)


async def read_live_anomalies_for_container(
    container_name: str,
    max_age_sec: int = MAX_CONTEXT_AGE_SECONDS,
    limit: int = MAX_REPORT_ITEMS,
) -> dict[str, Any]:
    """Ensures live stream + state watcher are active and returns regex-filtered anomalies."""
    await stream_manager.start_all()
    state = await inspect_container_state(container_name)
    report = stream_manager.get_bounded_anomalies(
        container=container_name,
        max_age_sec=max_age_sec,
        limit=limit,
    )
    report["container_state"] = state
    return report


async def consume_pushed_anomaly_alerts(max_items: int = 25) -> dict[str, Any]:
    """Drains pushed alerts emitted by Monitor's background stream/state watcher."""
    await stream_manager.start_all()
    alerts = stream_manager.drain_pushed_alerts(max_items=max_items)
    return {
        "pushed_alert_count": len(alerts),
        "alerts": alerts,
    }


def _safe_ident(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip())
    return cleaned or "service"


def build_live_monitor_subagent(container_name: str) -> Agent:
    safe_name = _safe_ident(container_name)
    return Agent(
        name=f"LiveLogMonitor_{safe_name}",
        model=LiteLlm(model=MODEL),
        description=f"Reads live regex-filtered Docker log anomalies and container state for `{container_name}`.",
        instruction=(
            f"Call `read_live_anomalies_for_container` once for container_name='{container_name}'. "
            "Do NOT run mutating commands or output raw non-matching logs. "
            "Output only a compact anomaly/state summary."
        ),
        tools=[FunctionTool(read_live_anomalies_for_container)],
        output_key=f"live_anomalies_{safe_name}",
    )


monitor_parallel = ParallelAgent(
    name="Monitor",
    description="Independent parallel live-log anomaly monitor using `docker logs -f`, state checks, and regex context limits.",
    sub_agents=[build_live_monitor_subagent(name) for name in MONITOR_CONTAINERS],
)

root_agent = monitor_parallel