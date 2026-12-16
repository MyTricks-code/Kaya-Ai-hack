from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm

AGENT_DIR = Path(__file__).resolve().parent
load_dotenv(dotenv_path=AGENT_DIR / ".env", override=True)

from rag_builder import root_agent as agent_a_subagent
from monitor import monitor_parallel

MODEL = os.getenv("MODEL", "openrouter/nvidia/nemotron-3.5-lightning:free")
if not os.getenv("OPENROUTER_API_KEY"):
    raise ValueError(f"OPENROUTER_API_KEY missing in {AGENT_DIR / '.env'} or environment")

root_agent = Agent(
    name="MainCoordinator",
    model=LiteLlm(model=MODEL),
    description="Top-level coordinator in ./agent routing policy/KG/code-verification tasks to Agent A.",
    instruction=(
        "You are the Main Agent. Delegate knowledge graph construction, policy/guardrail/trade-off/security indexing, "
        "and code change verification requests to `AgentACoordinator`. Keep responses clear and concise."
    ),
    sub_agents=[agent_a_subagent, monitor_parallel],
)