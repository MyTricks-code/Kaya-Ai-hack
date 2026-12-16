# Kaya AI --- AI-Powered Incident Detection & Root-Cause Assistant

Kaya AI is an incident-monitoring and root-cause analysis system built
with **Google Agent Development Kit (ADK)**. It monitors a multi-service
retail application running through Docker Compose, detects suspicious
logs and container lifecycle changes, and uses specialized agents to
analyze incidents and verify proposed code changes against
repository-specific policies.

> **Implementation status:** This README describes the code currently
> present in `main`. Features listed under Future Roadmap are planned
> and are not represented as completed functionality.

## Architecture

``` mermaid
flowchart TB
    subgraph TARGET["Target Environment — Docker Compose"]
        direction TB
        UI["retail-sample-ui-1"]
        ORD["retail-sample-orders-1"]
        CHECK["retail-sample-checkout-1"]
        CAT["retail-sample-catalog-1"]
        DEPS["Databases / Redis / RabbitMQ / OpenSearch"]
        UI --> ORD
        UI --> CHECK
        UI --> CAT
        ORD --> DEPS
        CHECK --> DEPS
        CAT --> DEPS
    end

    subgraph MONITORING["Monitoring Layer"]
        direction TB
        PM["MultiServiceLiveMonitor"]
        LOG["Docker log streams"]
        LIFE["Docker inspect lifecycle polling"]
        REGEX["Regex classification and severity"]
        BUFFER["Bounded per-service event buffers"]
        LOG --> REGEX
        LIFE --> BUFFER
        REGEX --> BUFFER
        PM --> LOG
        PM --> LIFE
    end

    UI --> PM
    ORD --> PM
    CHECK --> PM
    CAT --> PM

    subgraph ADK["Google ADK"]
        direction TB
        WEB["adk web"]
        COORD["MainCoordinator"]
        PAR["Monitor ParallelAgent"]
        subgraph SERVICE_AGENTS["Per-service monitoring agents"]
            M1["UI monitor"]
            M2["Orders monitor"]
            M3["Checkout monitor"]
            M4["Catalog monitor"]
        end
        RAG["Rag_Builder"]
        LOOP["CodeVerificationLoop"]
        AUDIT["KGAuditor"]
        WEB --> COORD
        COORD --> PAR
        PAR --> SERVICE_AGENTS
        M1 --> PM
        M2 --> PM
        M3 --> PM
        M4 --> PM
        COORD --> RAG
        RAG --> LOOP
        LOOP --> AUDIT
    end

    subgraph PROACTIVE["Independent Proactive Worker"]
        WORKER["agent.alert_worker"]
        DEBOUNCE["DebouncedAlertRunner"]
        RUNNER["ADK Runner"]
        OUTPUT["Terminal: PROACTIVE ALERT"]
        WORKER --> DEBOUNCE
        DEBOUNCE --> RUNNER
        RUNNER --> COORD
        RUNNER --> OUTPUT
    end

    BUFFER --> DEBOUNCE
```

### Current execution flow

1.  The retail application runs as Docker containers.
2.  `MultiServiceLiveMonitor` independently monitors Docker logs and
    container lifecycle state.
3.  Log lines are classified using regex rules and assigned a severity.
4.  Container lifecycle changes are detected using Docker inspection
    polling.
5.  Events are stored in bounded per-service buffers with event IDs.
6.  The ADK `Monitor` ParallelAgent exposes monitoring across configured
    services.
7.  `MainCoordinator` coordinates monitoring and delegates
    policy/RAG-related tasks to `Rag_Builder`.
8.  The independent proactive worker polls monitor snapshots, batches
    new high/critical events and invokes the ADK coordinator.
9.  Proactive alerts are currently printed to the worker terminal.

**Important:** The proactive worker and `adk web` are separate
processes. Start both to get interactive ADK access and independent
proactive monitoring.

------------------------------------------------------------------------

## 1. Repository structure

``` text
Kaya-Ai-hack/
│
├── agent/
│   ├── __init__.py
│   ├── agent.py                 # MainCoordinator and proactive alert runner
│   ├── alert_worker.py          # Independent proactive monitoring process
│   ├── chaos.py                 # Docker chaos testing utility
│   ├── requirements.txt         # Python dependencies
│   ├── .env.example             # Agent environment template
│   │
│   ├── monitor/
│   │   ├── __init__.py
│   │   └── agent.py             # Live logs, lifecycle monitoring, ParallelAgent
│   │
│   └── rag_builder/
│       ├── __init__.py
│       ├── agent.py             # RAG/KG building and code verification agent
│       └── kg_policy_store.py   # ChromaDB + policy graph implementation
│
├── test/
│   └── docker-compose.yaml      # Retail Store Sample App v1.6.3
│
├── plan.md
└── readme.md
```

### Main components

  -----------------------------------------------------------------------
  Component                           Responsibility
  ----------------------------------- -----------------------------------
  `MainCoordinator`                   Main ADK coordinator

  `Monitor`                           Parallel service-monitoring agents

  `MultiServiceLiveMonitor`           Docker logs and container lifecycle
                                      monitoring

  `DebouncedAlertRunner`              Deduplicates and batches new
                                      high/critical events

  `alert_worker.py`                   Runs proactive monitoring
                                      independently

  `Rag_Builder`                       Builds and queries the policy
                                      knowledge graph

  `CodeVerificationLoop`              Bounded verification workflow

  `KGAuditor`                         Audits proposed changes against
                                      retrieved rules

  `chaos.py`                          Injects container failures for
                                      testing
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 2. Prerequisites

Install the following before setting up Kaya:

-   Git
-   Python **3.11 or newer**
-   Docker Engine or Docker Desktop
-   Docker Compose v2 (`docker compose`)
-   An OpenRouter API key
-   A Google AI Studio API key for Gemini embeddings used by the RAG/KG
    component

Verify the installations:

``` bash
git --version
python3 --version
docker --version
docker compose version
```

Make sure Docker is running and your user can execute Docker commands.

The retail application includes several containers and OpenSearch.
Allocate sufficient RAM and disk space for the full Compose stack.

------------------------------------------------------------------------

## 3. Clone and install Kaya

Clone the repository:

``` bash
git clone https://github.com/MyTricks-code/Kaya-Ai-hack.git
cd Kaya-Ai-hack
```

Create and activate a virtual environment:

**Linux / macOS**

``` bash
python3 -m venv .venv
source .venv/bin/activate
```

**Windows PowerShell**

``` powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Install dependencies:

``` bash
python -m pip install --upgrade pip
pip install -r agent/requirements.txt
```

The dependencies include Google ADK, LiteLLM, ChromaDB, Google GenAI,
Docker-monitoring support and the other libraries pinned in
`agent/requirements.txt`.

------------------------------------------------------------------------

## 4. Configure environment variables

Create the agent environment file:

``` bash
cp agent/.env.example agent/.env
```

Open `agent/.env` and replace the placeholder values.

Required configuration:

``` env
# OpenRouter: used by the ADK agents through LiteLLM
OPENROUTER_API_KEY=your_openrouter_api_key

# Google AI Studio: used by Gemini embeddings in the RAG/KG component
GEMINI_API_KEY=your_google_ai_studio_api_key
GOOGLE_API_KEY=your_google_ai_studio_api_key

# Optional model override.
# If omitted, the current code defaults to:
# openrouter/nvidia/nemotron-3.5-lightning:free
MODEL=openrouter/nvidia/nemotron-3.5-lightning:free

# Containers monitored by Kaya
MONITOR_CONTAINERS=retail-sample-ui-1,retail-sample-orders-1,retail-sample-checkout-1,retail-sample-catalog-1

# Alert batching
MONITOR_DEBOUNCE_SEC=3.0

# Monitor buffer limits
MONITOR_MAX_ANOMALIES=40
MONITOR_MAX_REPORT_ITEMS=15

# Docker lifecycle polling interval
MONITOR_LIFECYCLE_POLL_SEC=1.0
```

Notes:

-   `OPENROUTER_API_KEY` is required by the current agent
    implementation.
-   `GEMINI_API_KEY` is required when the RAG/KG component performs
    Gemini embedding operations.
-   `GOOGLE_API_KEY` is accepted as a fallback for `GEMINI_API_KEY`.
-   `MODEL` is optional; the code has a default.
-   `GROQ_API_KEY` is not required by the current implementation.
-   The example file contains placeholders. Replace them with actual
    keys; do not leave `same` as a key value.
-   Do not commit `agent/.env` or share API keys.

The local ChromaDB and policy graph are stored under:

``` text
agent/.kg_store/
```

This directory is generated locally and is ignored by Git.

------------------------------------------------------------------------

## 5. Start the retail test server

Kaya monitors the AWS Retail Store Sample Application, pinned to
**v1.6.3**.

The Compose configuration is already included in:

``` text
test/docker-compose.yaml
```

Do not download another Compose file unless intentionally updating the
test environment.

### Configure the test server

From the repository root:

``` bash
printf 'DB_PASSWORD=local-dev-only-change-me\n' > test/.env
```

This is a local development password. Do not reuse it in a real
deployment.

### Pull the images

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  pull
```

### Start the full application

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  up -d --wait
```

The Compose project name is `retail-sample`.

The application includes:

-   UI
-   Catalog
-   Cart
-   Checkout
-   Orders
-   MariaDB
-   PostgreSQL
-   DynamoDB Local
-   Redis
-   RabbitMQ
-   OpenSearch

### Verify the containers

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  ps
```

Check the storefront:

``` bash
curl -I http://localhost:8888
```

Open the application:

**http://localhost:8888**

The UI is published on port `8888`. OpenSearch also publishes ports
`9200` and `9600`.

If the application is still starting, inspect its logs:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  logs --tail=100
```

To follow the UI logs:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  logs -f ui
```

Wait until the containers are healthy before testing Kaya.

------------------------------------------------------------------------

## 6. Start the Kaya ADK application

Run commands from the **repository root**, with the Python virtual
environment activated.

### Terminal 1 --- ADK Web

``` bash
adk web
```

Open:

**http://127.0.0.1:8000**

Select the `agent` application.

This starts the interactive ADK interface and loads the
`MainCoordinator` agent.

The coordinator can:

-   Inspect live service anomalies.
-   Delegate monitoring to the `Monitor` ParallelAgent.
-   Delegate policy and code-verification work to `Rag_Builder`.

### Terminal 2 --- Proactive monitoring worker

Keep the first terminal running. Open another terminal, activate the
same virtual environment, navigate to the repository root and run:

``` bash
python -m agent.alert_worker
```

Expected startup output:

``` text
Starting Kaya AI proactive monitoring worker...
Alert worker started. Monitoring Docker containers...
```

When a qualifying incident is detected, the worker invokes the ADK
coordinator and prints:

``` text
[PROACTIVE ALERT]
...
```

**You need both processes running:**

  -----------------------------------------------------------------------
  Process                             Purpose
  ----------------------------------- -----------------------------------
  `adk web`                           Interactive agent interface

  `python -m agent.alert_worker`      Independent proactive monitoring
                                      and terminal alerts
  -----------------------------------------------------------------------

The proactive worker is not automatically started by `adk web`.

------------------------------------------------------------------------

## 7. Monitoring behavior

### Log monitoring

Kaya uses Docker log streams:

``` bash
docker logs -f --since 0s --timestamps CONTAINER_NAME
```

The monitor classifies matching log lines into categories such as:

-   Fatal crashes
-   Network errors and timeouts
-   Authentication and access errors
-   Resource and I/O errors
-   General service errors

Events are assigned severity levels (`critical`, `high`, `medium`) and
stored in bounded per-service buffers.

### Container lifecycle monitoring

Log streams alone cannot reliably establish whether a container is
running.

Kaya separately polls Docker container state using `docker inspect`.

The current lifecycle monitoring recognizes events such as:

-   Container stopped
-   Container restarting
-   Container recovered
-   Container state changed
-   Container inspection error

The polling interval is configured through `MONITOR_LIFECYCLE_POLL_SEC`.

### Proactive alerting

The worker:

1.  Reads snapshots from the monitor.
2.  Finds new events.
3.  Filters for `critical` and `high` severity.
4.  Uses per-service event IDs to avoid repeatedly processing the same
    event.
5.  Batches events during the debounce interval.
6.  Invokes the ADK coordinator.
7.  Prints the resulting alert.

The current alert destination is the worker terminal. There is no
connected frontend notification system yet.

### Currently monitored containers

The default configuration monitors:

``` text
retail-sample-ui-1
retail-sample-orders-1
retail-sample-checkout-1
retail-sample-catalog-1
```

The Compose stack contains additional services and dependencies. They
are not automatically monitored just because they are running. Update
`MONITOR_CONTAINERS` if the monitoring scope changes.

------------------------------------------------------------------------

## 8. Inject failures and test Kaya

Kaya includes a chaos-testing utility:

``` text
agent/chaos.py
```

It uses Docker commands to kill or start containers.

**Important:** Always specify the exact target container. If no
container is supplied, the current script can select a random running
container. Never use that default when testing a shared or important
Docker environment.

### Test a UI container failure

With the retail stack and Kaya worker running:

``` bash
python -m agent.chaos retail-sample-ui-1 --signal SIGKILL
```

The script sends a SIGKILL to the specified container.

Because the Compose configuration uses `restart: always` for the UI,
Docker may automatically restart it.

Watch the proactive worker terminal for the stop and recovery events.

### Inspect the result

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  ps
```

Inspect recent UI logs:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  logs --tail=100 ui
```

If the container does not restart automatically, start it manually:

``` bash
python -m agent.chaos retail-sample-ui-1 --start
```

### What to expect

A successful lifecycle test should demonstrate:

1.  The monitor observes the container stopping.
2.  A lifecycle event is recorded.
3.  The proactive worker picks up the event.
4.  The ADK coordinator generates an alert.
5.  The monitor observes recovery if the container starts again.

A SIGKILL commonly produces exit code `137`. This does **not** by itself
prove an out-of-memory kill. Check Docker's `OOMKilled` state before
attributing the failure to memory pressure.

### Stop the test server

From the repository root:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  down
```

This stops and removes the Compose containers and network while
preserving named volumes.

To completely reset the test environment, including persistent volumes:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  down -v
```

**Warning:** `down -v` deletes persistent application data. Use it only
when a full reset is intended.

------------------------------------------------------------------------

## 9. RAGBUILDER and policy verification

`Rag_Builder` is the policy and knowledge-graph component of Kaya.

It uses:

-   ChromaDB for vector retrieval.
-   Gemini embeddings.
-   A local JSON policy graph.
-   Google ADK agents for verification.

Its implementation is located in:

``` text
agent/rag_builder/
```

### Current responsibilities

**Knowledge ingestion**

The `build_kg_resource` tool accepts policy or rule content and indexes
it into the local knowledge graph and ChromaDB.

Supported categories:

-   `policy`
-   `guardrails`
-   `trade_offs`
-   `security`

**Rule retrieval**

The `retrieve_kg_rules` tool retrieves relevant indexed clauses and
graph context for a proposed change.

**Verification**

The `CodeVerificationLoop` runs the `KGAuditor` agent, which produces a
verdict:

-   `PASS`
-   `NEEDS_REVISION`
-   `BLOCKED`

The loop is bounded to a maximum of two iterations.

### Adding repository rules

Open the `Rag_Builder` agent in the ADK interface and provide the actual
maintainer rules or repository policy content.

Ask it to ingest the content using `build_kg_resource`, with an
appropriate source name, category and scope.

For example, a rule could specify that production database mutations
must use the repository's transaction layer.

Do not assume the knowledge base is populated just because the agent
starts successfully. It must be supplied with rules before it can
retrieve and verify them.

------------------------------------------------------------------------

## 10. Troubleshooting

  -----------------------------------------------------------------------
  Problem                             What to check
  ----------------------------------- -----------------------------------
  `OPENROUTER_API_KEY missing`        Check `agent/.env` and ensure the
                                      key is valid

  Gemini embedding errors             Check `GEMINI_API_KEY` and Google
                                      AI Studio access

  Docker permission denied            Verify Docker is running and your
                                      user has Docker access

  Container not found                 Check `docker compose ps` and
                                      `MONITOR_CONTAINERS`

  No proactive alerts                 Confirm `agent.alert_worker` is
                                      running and inspect worker logs

  ADK Web cannot load agent           Run `adk web` from the repository
                                      root with the virtual environment
                                      activated

  Storefront unavailable              Check Compose health and UI logs

  RAG returns no relevant rules       Ingest policy content before
                                      querying

  Container stops but no event        Check lifecycle polling, container
  appears                             name and whether the state
                                      transition was long enough to
                                      observe
  -----------------------------------------------------------------------

### Useful debugging commands

List running containers:

``` bash
docker ps --format "table {{.Names}}\t{{.Status}}"
```

Inspect a container's state:

``` bash
docker inspect retail-sample-ui-1 --format '{{json .State}}'
```

Follow all application logs:

``` bash
docker compose \
  --env-file test/.env \
  -f test/docker-compose.yaml \
  logs -f
```

------------------------------------------------------------------------

## 11. Current limitations

The following are important when developing or demonstrating the current
implementation:

1.  Proactive alerts are printed to the worker terminal; there is no
    frontend alert dashboard or WebSocket delivery.
2.  The monitor uses regex-based log classification. It is not a
    complete semantic root-cause engine.
3.  The lifecycle monitor uses polling; extremely short state
    transitions can be missed.
4.  The current chaos utility can select a random running container if
    no target is supplied. Always pass an explicit target.
5.  The RAG/KG component verifies proposed changes against indexed
    rules, but it does not independently calculate a verified
    repository-wide blast radius.
6.  Claude Code/MCP remediation is not integrated yet.
7.  There is no implemented patch application or production remediation
    executor.
8.  There is no completed end-to-end human approval and rollback
    workflow.
9.  The repository currently does not contain a dedicated automated test
    suite. The Docker retail application and chaos utility are used for
    manual integration testing.

------------------------------------------------------------------------

## 12. Future roadmap

The following is the intended next architecture, not current
functionality.

### Phase 1 --- Better incident intelligence

-   Correlate repeated container failures into a single incident.
-   Track recovery and recurrence.
-   Separate primary root causes from downstream symptoms.
-   Add incident timelines and structured incident records.

### Phase 2 --- Claude Code through MCP

Integrate Claude Code as the repository-level remediation engineer.

It should receive:

-   Incident context.
-   Relevant logs and container state.
-   Repository structure.
-   Relevant source files and configuration.
-   Relevant runbooks and operational context.

It should propose code or DevOps changes and return a patch, explanation
and expected impact.

### Phase 3 --- Blast-radius analysis

Calculate and report:

-   Changed files.
-   Direct dependencies.
-   Potentially affected services.
-   Configuration changes.
-   Relevant tests.
-   Potential breaking changes.

Use deterministic repository tooling for the actual diff and dependency
analysis; use the model to explain the findings.

### Phase 4 --- RAGBUILDER policy gate

Pass the proposed patch to the existing RAGBUILDER system.

Validate the actual diff against repository-maintainer policies,
guardrails, security rules and trade-offs.

A failed or blocked validation must prevent execution.

### Phase 5 --- Preview and human approval

Before making changes, show:

-   Incident summary.
-   Proposed fix or rollback.
-   Actual code diff.
-   Blast radius.
-   RAGBUILDER validation verdict.
-   Risks and expected downtime.
-   Verification plan.
-   Rollback plan.

Require explicit human approval tied to the exact patch being approved.

### Phase 6 --- Controlled remediation

-   Apply approved patches in an isolated Git worktree or branch.
-   Run relevant tests and validation.
-   Keep patch application separate from deployment approval.
-   Use a restricted executor rather than giving the remediation model
    unrestricted production Docker access.
-   Verify the original incident is resolved.
-   Record the remediation result.

### Intended future workflow

``` mermaid
flowchart TD
    A["Kaya detects incident"] --> B["Build incident context"]
    B --> C["Claude Code via MCP"]
    C --> D["Proposed patch + explanation"]
    D --> E["Deterministic blast-radius analysis"]
    E --> F["RAGBUILDER policy validation"]
    F --> G{"Validation passed?"}
    G -->|No| H["Reject or request revision"]
    H --> C
    G -->|Yes| I["Human reviews preview"]
    I --> J{"Approved?"}
    J -->|No| K["Reject proposal"]
    J -->|Yes| L["Apply patch in isolated worktree"]
    L --> M["Run tests"]
    M --> N{"Tests passed?"}
    N -->|No| O["Report failure / revert worktree"]
    N -->|Yes| P["Separate deployment approval"]
    P --> Q["Controlled deployment"]
    Q --> R["Post-remediation verification"]
```

------------------------------------------------------------------------

## 13. Development guidelines

For everyone contributing to Kaya:

-   Read the existing implementation before changing agent behavior.
-   Keep monitoring, orchestration, policy validation and execution
    responsibilities separate.
-   Do not let an LLM directly execute destructive operations.
-   Never treat an LLM-generated explanation as proof that a container
    is healthy.
-   Preserve the distinction between observed facts and inferred root
    causes.
-   Keep API keys, environment files and local ChromaDB data out of Git.
-   Test changes against the pinned retail application before merging.
-   Update this README whenever setup commands, environment variables,
    entrypoints or architecture change.

## Repository

**GitHub:** https://github.com/MyTricks-code/Kaya-Ai-hack

**Target application:**
https://github.com/aws-containers/retail-store-sample-app

**Pinned target version:** `v1.6.3`