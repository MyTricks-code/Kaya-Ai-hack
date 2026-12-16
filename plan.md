# PS5 Hackathon Plan (`plan.md`)

## 1. Problem Statement & Why PS5
- **Selected Problem Statement:** **PS5** — AI Root-Cause Outage Assistant.
- **Why PS5 over other tracks:**
  - Lower competition than hype-heavy AI security/vision tracks (and avoids PS7's strict `<1MB` vision model and offline-only constraints).
  - Cleaner orchestration and more predictable live demo behavior than multi-agent swarms.
  - Clear operational value: separates the **primary upstream root cause** from **downstream cascade noise**, maps **blast radius**, matches **runbooks**, and executes **human-approved** recovery (`break -> diagnose -> approve -> heal`).

---

## 2. Pinned Target System (`v1.6.3`)
- **Repository:** `https://github.com/aws-containers/retail-store-sample-app`
- **Pinned Version:** `v1.6.3`
- **Pinned Compose Download URL:** `https://github.com/aws-containers/retail-store-sample-app/releases/download/v1.6.3/docker-compose.yaml`
- **Why this setup:** Real multi-service e-commerce architecture (`ui`, `catalog`, `carts`, `orders`, `checkout`, plus backing stores/queues) runnable via Docker Compose without Kubernetes cluster overhead, giving real logs and dependency cascades for a live demo.

---

## 3. Architecture & Runbooks to Create
Because the upstream sample app provides the running system and logs—not custom operational runbooks or a tailored dependency map—the team will create:
1. **`architecture.md` (with Mermaid graph + blast radius rules):** Documents who calls whom and which user flows break when each service or database degrades.
2. **`runbooks.md` (`RB-001`, `RB-002`, `RB-003`):** Concise remediation guides mapping symptoms and primary root causes to safe recovery actions and verification checks.

---

## 4. Tech Stack & Agent Design
- **Runtime / Target Stack:** Docker Compose (`retail-store-sample-app` `v1.6.3`), Python 3.11+, `chaos.py` fault injector + traffic generator.
- **Agent Framework:** **Google ADK** (`google-adk` with Gemini) using:
  - Telemetry + docs tool (container states, recent service logs, `architecture.md`, `runbooks.md`).
  - Human-in-the-loop recovery tool (`require_confirmation=True`) so recovery commands only execute after explicit approval.
- **Demo UI:** Start with `adk web` (in-memory session mode) to validate tool calls and approval prompts, then layer a clean dashboard showing live outage timer, root cause vs. cascade noise, blast radius, and approval state.

---

## 5. 24-Hour Execution Plan
- **Hours 0–4 (Boot & Artifacts):** Download `v1.6.3` `docker-compose.yaml`, bring up the stack, verify storefront health, check disk/container stats, and write `architecture.md`, `runbooks.md`, and `chaos.py`.
- **Hours 4–10 (ADK Diagnosis & HITL Loop):** Wire the Google ADK agent tools, test fault injection across services, and verify accurate primary root-cause detection, blast-radius mapping, and human approval before recovery.
- **Hours 10–17 (Dashboard & Flow Polish):** Build the hackathon UI around the `break -> diagnose -> approve -> heal` flow with clear time-to-diagnose / time-to-heal metrics.
- **Hours 17–21 (Hardening & Edge Cases):** Test repeat resets (`docker compose down -v` / clean re-runs), log volume limits, error recovery, and failure modes under load.
- **Hours 21–24 (Demo & Backup):** Rehearse the live pitch and record a clean backup video of the full incident-to-recovery run.