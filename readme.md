run this to setup test server

```
mkdir -p test && cd test && curl -fsSL -o docker-compose.yaml https://github.com/aws-containers/retail-store-sample-app/releases/download/v1.6.3/docker-compose.yaml && printf 'DB_PASSWORD=RetailStorePass123!\n' > .env && docker compose --env-file .env -f docker-compose.yaml down -v && docker compose --env-file .env -f docker-compose.yaml pull && (docker compose --env-file .env -f docker-compose.yaml up -d --wait || docker compose --env-file .env -f docker-compose.yaml up -d --wait) && docker compose --env-file .env -f docker-compose.yaml ps && curl -I -s http://localhost:8888 | head -n 5
```

# Google ADK Architecture — PS5 Root-Cause Outage Assistant

## 1. High-Level ADK Agent & Tool Topology
```mermaid
flowchart TD
    START(["Service Failure Detected<br/>(e.g. Service A, S_B, S_C)"]) --> ADK_ENTRY["adk -> Agent A (Coordinator)<br/>Loads docs + rollback + guardrails + trade-offs"]

    ADK_ENTRY --> PAR_AGENT

    subgraph PAR_AGENT["ParallelAgent: Monitors"]
        direction TB
        MON_MAIN["Agent Monitors<br/>Setup process & logs"]
        MON_A["Service A<br/>failure detected"]
        MON_B["S_B<br/>failure / status"]
        MON_C["S_C<br/>failure / status"]

        MON_MAIN --> MON_A
        MON_MAIN --> MON_B
        MON_MAIN --> MON_C
    end

    MON_A --> SPEC
    MON_B --> SPEC
    MON_C --> SPEC

    SPEC["Specialist / Specialist Agent<br/>Find bugs (digs through all of them)"] --> COORD_HITL

    COORD_HITL["Coordinator & Human<br/>Identifies the vital root cause<br/>& looks for the correct change"]

    COORD_HITL --> VERIFY["Verifies the change<br/>(Suggested change)"]
    VERIFY --> HITL_FIX["Human in the loop<br/>Fixes it (approval + execution)"]
    HITL_FIX --> POST_CHECK["Post-Fix Verification<br/>Confirm health & logs recover"]
```