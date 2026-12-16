import os
from typing import Any
from pathlib import Path
from dotenv import load_dotenv
from google.adk.agents import Agent, LoopAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import FunctionTool, exit_loop

from .kg_policy_store import ingest_resource_to_kg, query_kg_for_verification

AGENT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

MODEL = os.getenv("MODEL", "openrouter/nvidia/nemotron-3.5-lightning:free")
if not os.getenv("OPENROUTER_API_KEY"):
    raise ValueError("OPENROUTER_API_KEY is missing from environment")


def build_kg_resource(
    source_name: str,
    content: str,
    category: str = "",
    scope: str = "global",
    related_nodes: list[str] | None = None,
) -> dict[str, Any]:
    """Function 1: Builds/updates local KG + Chroma vector DB (policy, guardrails, trade-offs, security)."""
    return ingest_resource_to_kg(
        source_name=source_name,
        content=content,
        category=category,
        scope=scope,
        related_to=related_nodes,
    )


def retrieve_kg_rules(suggested_change: str, target_scope: str = "") -> dict[str, Any]:
    """Function 2a: Retrieves relevant KG nodes, edges, and indexed rules for a proposed code change."""
    return query_kg_for_verification(
        proposed_change=suggested_change,
        target_scope=target_scope,
        top_k=5,
    )


# Optional bounded verification loop (max 2 passes to keep token cost low)
kg_auditor = Agent(
    name="KGAuditor",
    model=LiteLlm(model=MODEL),
    description="Audits a proposed code change against retrieved KG policy, guardrails, trade-offs, and security rules.",
    instruction="""
Given the user's proposed change and retrieved KG rules/graph context:
Produce a concise verification report with:
- Verdict: PASS | NEEDS_REVISION | BLOCKED
- Security & Guardrail Findings
- Policy & Trade-Off Alignment
- Concrete Fix / Safer Alternative (if not PASS)

Then call `exit_loop` once the audit report is complete.
""",
    tools=[exit_loop],
    output_key="audit_report",
)

verification_loop = LoopAgent(
    name="CodeVerificationLoop",
    description="Runs a bounded verification pass against indexed KG rules.",
    sub_agents=[kg_auditor],
    max_iterations=2,
)

root_agent = Agent(
    name="AgentACoordinator",
    model=LiteLlm(model=MODEL),
    description="User-facing Agent A: builds KG/RAG from user resources and verifies suggested code edits.",
    instruction="""
You are Agent A. You have two main responsibilities:
1. Build/update the local knowledge graph & vector index from direct user resources/rules across
   policy, deliberate guardrails, code trade-offs, and code security using `build_kg_resource`.
2. Verify suggested code changes against the KG using `retrieve_kg_rules` first, then run
   `CodeVerificationLoop` (or present the structured verdict directly) without inventing unindexed rules.

Keep responses concise and token-efficient.
""",
    tools=[
        FunctionTool(build_kg_resource),
        FunctionTool(retrieve_kg_rules),
    ],
    sub_agents=[verification_loop],
)