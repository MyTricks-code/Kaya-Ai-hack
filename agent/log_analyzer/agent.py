
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import FunctionTool, ToolContext

AGENT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

MODEL = os.getenv(
    "MODEL",
    "openrouter/nvidia/nemotron-3.5-lightning:free",
)

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_EVENTS = 250

# Use the exact same Chroma knowledge base as Rag_Builder.
from ..rag_builder.kg_policy_store import query_kg_for_verification


SEVERITY_PATTERNS = {
    "critical": re.compile(
        r"\b(FATAL|CRITICAL|PANIC|OUT OF MEMORY|SEGMENTATION FAULT)\b",
        re.IGNORECASE,
    ),
    "error": re.compile(
        r"\b(ERROR|ERR|EXCEPTION|FAILED|FAILURE)\b",
        re.IGNORECASE,
    ),
    "warning": re.compile(
        r"\b(WARN|WARNING|DEPRECATED|RETRYING)\b",
        re.IGNORECASE,
    ),
}

ID_PATTERNS = {
    "request_id": re.compile(
        r"\b(?:request[_-]?id|req[_-]?id)\s*[=:]\s*['\"]?([a-zA-Z0-9._:-]+)",
        re.IGNORECASE,
    ),
    "trace_id": re.compile(
        r"\btrace[_-]?id\s*[=:]\s*['\"]?([a-zA-Z0-9._:-]+)",
        re.IGNORECASE,
    ),
    "correlation_id": re.compile(
        r"\bcorrelation[_-]?id\s*[=:]\s*['\"]?([a-zA-Z0-9._:-]+)",
        re.IGNORECASE,
    ),
}

TIMESTAMP_PATTERN = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)


def _get_filename(part: Any, index: int) -> str:
    """Best-effort filename extraction across ADK upload representations."""

    for obj in (part, getattr(part, "inline_data", None),
                getattr(part, "file_data", None)):
        if obj is None:
            continue

        for attr in ("display_name", "filename", "name"):
            value = getattr(obj, attr, None)
            if isinstance(value, str) and value.strip():
                return Path(value).name

        uri = getattr(obj, "file_uri", None)
        if isinstance(uri, str) and uri.strip():
            return Path(uri.split("?")[0]).name

    return f"uploaded_file_{index}.txt"


def _read_uploaded_files(
    tool_context: ToolContext,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Read supported text attachments from the initial user message."""

    content = getattr(tool_context, "user_content", None)
    if content is None or not getattr(content, "parts", None):
        return [], [
            "No uploaded file parts were visible in ToolContext.user_content."
        ]

    files: list[dict[str, Any]] = []
    errors: list[str] = []
    total_bytes = 0

    for index, part in enumerate(content.parts, start=1):
        blob = getattr(part, "inline_data", None)
        if blob is None:
            continue

        filename = _get_filename(part, index)
        suffix = Path(filename).suffix.lower()

        if suffix not in {".log", ".txt"}:
            continue

        raw = getattr(blob, "data", None)
        if not isinstance(raw, bytes):
            errors.append(f"{filename}: attachment data was not bytes.")
            continue

        if len(raw) > MAX_FILE_BYTES:
            errors.append(f"{filename}: exceeds the 10 MB per-file limit.")
            continue

        if total_bytes + len(raw) > MAX_TOTAL_BYTES:
            errors.append("20 MB total upload limit reached.")
            break

        mime_type = getattr(blob, "mime_type", "") or ""
        if mime_type and not (
            mime_type.startswith("text/")
            or mime_type == "application/octet-stream"
        ):
            errors.append(
                f"{filename}: unsupported MIME type {mime_type}."
            )
            continue

        text = raw.decode("utf-8", errors="replace")
        files.append({
            "filename": filename,
            "content": text,
            "bytes": len(raw),
        })
        total_bytes += len(raw)

    if not files and not errors:
        errors.append(
            "No .log or .txt inline attachments were found in this message."
        )

    return files, errors


def _extract_events(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    for file in files:
        for line_number, line in enumerate(
            file["content"].splitlines(), start=1
        ):
            if not line.strip():
                continue

            severity = None
            for level, pattern in SEVERITY_PATTERNS.items():
                if pattern.search(line):
                    severity = level
                    break

            if severity is None:
                continue

            identifiers = {}
            for key, pattern in ID_PATTERNS.items():
                match = pattern.search(line)
                if match:
                    identifiers[key] = match.group(1)

            timestamp_match = TIMESTAMP_PATTERN.search(line)

            events.append({
                "file": file["filename"],
                "line": line_number,
                "severity": severity,
                "timestamp": (
                    timestamp_match.group(0)
                    if timestamp_match else None
                ),
                "identifiers": identifiers,
                "message": line.strip()[:1000],
            })

            if len(events) >= MAX_EVENTS:
                return events

    return events


def _group_correlated_events(
    events: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}

    for event in events:
        identifiers = event["identifiers"]

        if identifiers:
            for key, value in identifiers.items():
                group_key = f"{key}:{value}"
                groups.setdefault(group_key, []).append(event)
        else:
            # Events without IDs remain separate; do not imply correlation.
            group_key = (
                f"unlinked:{event['file']}:{event['line']}"
            )
            groups[group_key] = [event]

    return groups


def analyze_uploaded_logs(
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Read uploaded logs, extract events, and retrieve relevant KG context."""

    files, upload_errors = _read_uploaded_files(tool_context)

    if not files:
        return {
            "status": "no_supported_files",
            "upload_errors": upload_errors,
            "hint": "Upload one or more .log or .txt files in this message.",
        }

    events = _extract_events(files)
    groups = _group_correlated_events(events)

    # Query the same knowledge base used by Rag_Builder.
    symptoms = "\n".join(
        f"{event['severity'].upper()}: {event['message']}"
        for event in events[:50]
    )

    if not symptoms:
        symptoms = (
            "No explicit error, warning, or critical patterns were found. "
            "Retrieve any relevant operational guidance for log analysis."
        )

    try:
        knowledge_context = query_kg_for_verification(
            proposed_change=(
                "Production log incident investigation.\n"
                "Identify relevant known policies, guardrails, "
                "security rules, and operational context.\n"
                f"Observed log events:\n{symptoms}"
            ),
            target_scope="",
            top_k=5,
        )
    except Exception as exc:
        knowledge_context = {
            "retrieval_error": f"{type(exc).__name__}: {exc}"
        }

    return {
        "status": "success",
        "files_analyzed": [
            {
                "filename": file["filename"],
                "bytes": file["bytes"],
                "line_count": len(file["content"].splitlines()),
            }
            for file in files
        ],
        "upload_errors": upload_errors,
        "event_count": len(events),
        "events": events,
        "correlation_groups": groups,
        "knowledge_base_context": knowledge_context,
        "limits": {
            "max_file_bytes": MAX_FILE_BYTES,
            "max_total_bytes": MAX_TOTAL_BYTES,
            "max_events": MAX_EVENTS,
        },
    }


root_agent = Agent(
    name="LogAnalysisAgent",
    model=LiteLlm(model=MODEL),
    description=(
        "Analyzes multiple uploaded .log and .txt files, "
        "extracts important events, correlates shared identifiers, "
        "and checks findings against the existing RAG knowledge base."
    ),
    instruction="""
You are LogAnalysisAgent, a multi-file log investigation specialist.

WORKFLOW:
1. Always call analyze_uploaded_logs first for a new log-analysis request.
2. Inspect every returned file and event.
3. Correlate events only when they share an actual request ID,
   trace ID, or correlation ID. Never invent relationships.
4. Use the retrieved knowledge_base_context as supporting context.
   Clearly distinguish retrieved knowledge from direct log evidence.
5. Identify likely root causes, affected components, and the
   sequence of relevant events when timestamps support it.
6. Highlight critical errors, repeated failures, warnings,
   authentication problems, network failures, and resource issues.
7. Cite exact filenames and line numbers for important findings.
8. If no events are extracted, say so. Do not claim the system
   is healthy merely because no regex matched.
9. If file metadata or upload access is missing, explain that
   limitation instead of fabricating file names or contents.

REPORT FORMAT:
- Executive Summary
- Critical Findings
- Cross-file Correlations
- Likely Root Cause(s)
- Relevant Knowledge Base Context
- Recommended Investigation Steps
- Files Analyzed and Coverage Limitations

IMPORTANT:
- Do not ingest uploaded logs into the knowledge base.
- Do not modify Docker services or live monitoring.
- Do not invent timestamps, line numbers, IDs, or root causes.
- Keep evidence and hypotheses clearly separated.
""",
    tools=[FunctionTool(analyze_uploaded_logs)],
)
