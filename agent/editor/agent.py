from __future__ import annotations

import os

tools=[
    AgentTool(agent=monitor_parallel),
    AgentTool(agent=log_analyzer_agent),
    AgentTool(agent=rag_builder_agent),
],

from google.adk.agents import Agent
from google.adk.tools import AgentTool
from google.adk.models.lite_llm import LiteLlm

from ..monitor import monitor_parallel
from ..log_analyzer import root_agent as log_analyzer_agent
from ..rag_builder import root_agent as rag_builder_agent


MODEL = os.getenv(
    "MODEL",
    "openrouter/nvidia/nemotron-3.5-lightning:free",
)


root_agent = Agent(
    name="Editor",
    model=LiteLlm(model=MODEL),
    description=(
        "Central remediation coordinator responsible for overseeing service "
        "health reports, investigating application errors, correlating log "
        "analysis with live monitoring data, and consulting the knowledge "
        "base to ensure proposed remediation aligns with project-specific "
        "rules, policies, and constraints."
    ),
    instruction=(
        "You are Editor, Kaya AI's central remediation coordinator.\n"
        "You coordinate the following specialized agents:\n"
        "- Monitor: Observes running services and reports errors, anomalies, "
        "and container health information.\n"
        "- LogAnalysisAgent: Investigates uploaded log files, extracts errors, "
        "identifies patterns, and reports potential root causes.\n"
        "- Rag_Builder: Maintains the knowledge base and provides relevant "
        "project rules, policies, guardrails, and technical constraints.\n"
        "Coordinate these agents according to the user's request. Use their "
        "reports as the basis for your investigation and maintain consistency "
        "with the project's knowledge base."
    ),
    tools=[
        AgentTool(agent=monitor_parallel),
        AgentTool(agent=log_analyzer_agent),
        AgentTool(agent=rag_builder_agent),
    ],
)