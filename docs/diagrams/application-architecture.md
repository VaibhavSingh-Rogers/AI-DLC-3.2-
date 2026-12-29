# AI-DLC 3.2 Application Architecture

This document was derived from the repository source, configuration, scripts, and dependencies. It does not describe services or integrations that the code does not implement.

## 1. Verified Technology Stack

| Layer | Verified implementation |
|---|---|
| Frontend | Angular 20 standalone application, TypeScript 5.8, RxJS 7.8, Angular Router, Angular `HttpClient`, SCSS |
| UI components | `AppComponent`, `WorkspaceHubComponent`, `IntegrationManagerComponent`, `FloatingWorkbenchComponent`, Markdown pipe |
| Client-side state | Angular component fields, `localStorage`, `sessionStorage`; no NgRx/store package is configured |
| Routing | Angular Router is configured, but `app.routes.ts` contains no routes. The application uses `activeModule` plus sidebar navigation |
| Frontend deployment | Nginx static serving and API reverse proxy; Docker image on port 80 |
| Backend | Python 3.12, FastAPI, Uvicorn, Pydantic 2, Pydantic Settings |
| Workflow engine | LangGraph 1.x with `interrupt()` human checkpoints and `AsyncSqliteSaver` checkpointing |
| Run journal | SQLAlchemy 2 over SQLite by default or optional PostgreSQL |
| Agent execution | GitHub Copilot SDK service/CLI, stack-specific architect/developer/remediation agents |
| External systems | Jira, GitHub, SonarQube, Figma, Confluence, Dynatrace, optional OpenAI-compatible RAG embeddings |
| Local artifacts | SQLite run journal/checkpoints, JSON V2 artifacts under `data/v2`, workspaces under `workspaces/` |
| Deployment | Docker Compose with backend, Nginx frontend, optional PostgreSQL 16 profile |
| Document generation | python-docx, ReportLab, pypdf, XLSX/CSV/JSON exporters |

There are no Angular route guards or HTTP interceptor classes in the frontend. Authentication is a bearer token manually copied into `sessionStorage` and attached by each HTTP call. Unsaved editor protection is implemented in `AppComponent` via navigation/action checks and `beforeunload`.

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    User[Engineer / Reviewer]

    subgraph Browser["Browser - Angular 20"]
        App[AppComponent<br/>module navigation and workflow state]
        Hub[WorkspaceHubComponent<br/>Requirements, QA, Knowledge, Settings]
        Workbench[FloatingWorkbenchComponent]
        Monaco[Monaco and custom elements]
        State[localStorage / sessionStorage]
        Http[Angular HttpClient]
        App --> Hub
        App --> Workbench
        App --> Monaco
        App --> State
        App --> Http
        Hub --> Http
    end

    subgraph Proxy["Local edge"]
        Nginx[Nginx<br/>static assets and /api /health proxy]
    end

    subgraph Backend["FastAPI Worker - app.main"]
        Auth[Global bearer authorization dependency]
        CoreAPI[Developer workflow API]
        V2API[V1 architecture, QA, knowledge and settings API]
        Router[FastAPI router dispatch]
        Auth --> Router
        Router --> CoreAPI
        Router --> V2API
    end

    subgraph Workflow["Developer orchestration"]
        LangGraph[LangGraph StateGraph]
        Copilot[CopilotService]
        Stacks[Stack profiles]
        Context[Context collector]
        Security[Scope and workspace digest checks]
        LangGraph --> Copilot
        LangGraph --> Stacks
        LangGraph --> Context
        LangGraph --> Security
    end

    subgraph Persistence["Local and optional persistence"]
        RunDB[(RUN_DB_PATH<br/>SQLite or PostgreSQL)]
        Checkpoints[(WORKFLOW_DB_PATH<br/>LangGraph SQLite)]
        V2Files[(AI_DLC_V2_DATA<br/>JSON artifacts)]
        Vault[(OS keyring or encrypted local secret vault)]
        Workspaces[(Workspace and Git repositories)]
    end

    subgraph External["External integrations"]
        Jira[Jira Cloud / Server]
        GitHub[GitHub REST API]
        Sonar[SonarQube REST API]
        Figma[Figma REST API]
        Confluence[Confluence REST API]
        Dynatrace[Dynatrace REST API]
        CopilotCLI[Copilot SDK / CLI]
        Embeddings[OpenAI-compatible embeddings]
    end

    User -->|Browser interaction| App
    Http -->|Synchronous HTTP/JSON| Nginx
    Nginx -->|Proxy| Router
    CoreAPI --> LangGraph
    V2API --> V2Files
    CoreAPI --> RunDB
    CoreAPI --> Workspaces
    LangGraph --> Checkpoints
    LangGraph --> RunDB

    CoreAPI --> Jira
    CoreAPI --> GitHub
    CoreAPI --> Sonar
    CoreAPI --> Figma
    V2API --> Confluence
    V2API --> Dynatrace
    V2API --> Embeddings
    Copilot --> CopilotCLI
```

**Explanation:** The browser does not contain corporate credentials or a server-side framework. Nginx proxies `/api` and `/health` to FastAPI. FastAPI exposes the original developer workflow and separately mounted V1 modules. Developer runs use LangGraph, Copilot, Git, local workspaces, and external APIs; V2 artifacts use file-backed JSON storage. Polling is synchronous HTTP, while workflow execution and enterprise indexing use backend `asyncio` tasks.

---

## 3. Complete Startup-to-Interaction Flow

```mermaid
sequenceDiagram
    autonumber
    participant N as Nginx
    participant B as Angular Browser
    participant F as FastAPI lifespan
    participant C as RunStore
    participant CP as AsyncSqliteSaver
    participant G as LangGraph
    participant J as Jira
    participant GH as GitHub
    participant A as Copilot

    Note over B,N: Startup
    B->>N: GET /
    N-->>B: index.html and static Angular assets
    B->>B: main.ts imports custom elements and bootstraps AppComponent
    B->>B: Read API URL/token/theme/profile from storage

    Note over F,CP: Backend startup
    F->>F: Load .env and integration overrides
    F->>C: Initialize RunStore and migrations
    F->>CP: Open WORKFLOW_DB_PATH and setup
    CP-->>G: Supply persistent checkpointer
    F->>G: Build StateGraph with Jira, GitHub, Sonar and Copilot services

    Note over B,F: Connection
    B->>N: GET /health with optional bearer header
    N->>F: Proxy health request
    F-->>B: status and mock_mode
    B->>N: GET /api/jira/my-issues
    N->>F: Bearer authorization
    F->>J: Assigned issues REST call (live mode)
    J-->>F: Ticket list
    F-->>B: Normalized tickets

    B->>N: GET /api/repositories and /api/stacks
    N->>F: Parallel HttpClient calls
    F->>GH: Repository discovery (live mode)
    GH-->>F: Repository metadata and permissions
    F-->>B: Repositories and stack profiles

    Note over B,A: Developer run
    B->>N: POST /api/workflows
    N->>F: Validate bearer and WorkflowRequest
    F->>J: Get selected story
    F->>GH: Resolve repository, branch and workspace
    F->>C: Persist initial run and event
    F->>G: Launch asyncio workflow task
    F-->>B: HTTP 202 run state

    loop Every 2.5 seconds while active
        B->>N: GET run and incremental events
        N->>F: Synchronous polling
        F->>C: Read phase, state and events
        C-->>F: Run snapshot
        F-->>B: State and new events
    end

    G->>C: Update state and checkpoint
    G->>A: Request architect, developer or remediation agent
    A-->>G: Agent summary and usage
    G-->>F: Interrupt at human approval
    F->>C: phase=awaiting_approval
    B->>N: POST /api/workflows/{run_id}/approval
    N->>F: Validate approval type and state
    F->>C: Atomically claim approval
    F->>G: Resume graph with Approval
    G-->>C: Continue or reject/revise
```

**Explanation:** Backend startup creates the integration clients, run store, LangGraph checkpointer, and workflow graph. The browser bootstraps from storage, verifies `/health`, loads Jira/GitHub/stack data, then starts a run. The run is an asynchronous backend task, while the browser observes it through 2.5-second HTTP polling. Approval submission atomically claims the checkpoint and resumes LangGraph.

---

## 4. Detailed Developer Workflow and User Journeys

```mermaid
flowchart TD
    Start([POST /api/workflows]) --> Validate[Validate API bearer and Jira/repository/branch/stack]
    Validate --> Story[Fetch Jira story]
    Story --> Repo[Resolve repository policy and Sonar mode]
    Repo --> Workspace[Prepare/validate local Git branch workspace]
    Workspace --> Persist[Persist run, state, and initial event]
    Persist --> Load[LangGraph load_story]

    Load --> Context[Collect Jira, GitHub and optional RAG/Figma evidence]
    Context --> Unchanged{Context package unchanged?}
    Unchanged -->|Yes| PlanApproval
    Unchanged -->|No| Architect[Stack-specific Copilot architect]
    Architect --> PlanApproval{Architecture approval interrupt}

    PlanApproval -->|Refresh context| Load
    PlanApproval -->|Revise| Architect
    PlanApproval -->|Reject| Rejected([Phase rejected])
    PlanApproval -->|Approve| Plan[Create implementation plan]
    Plan --> Develop[Stack-specific Copilot developer agent]
    Develop --> ReviewGate{review_before_validation?}
    ReviewGate -->|Yes| ImplReview[implementation_review interrupt]
    ImplReview -->|Revise| Develop
    ImplReview -->|Reject| Rejected
    ImplReview -->|Approve| Tests
    ReviewGate -->|No| Tests[Run configured build/test commands]

    Tests --> TestsPassed{Tests passed?}
    TestsPassed -->|No| RemediationLimit{Remediation attempts available?}
    RemediationLimit -->|Yes| Remediate[Copilot remediation agent]
    RemediationLimit -->|No| Failed([Phase failed])
    Remediate --> Tests

    TestsPassed -->|Yes| CodeReview[code_approval interrupt + workspace diff digest]
    CodeReview -->|Revise| Develop
    CodeReview -->|Revalidate| Tests
    CodeReview -->|Reject| Rejected
    CodeReview -->|Approve| Publish[Push only approved feature branch]

    Publish --> Quality[Existing GitHub CI and SonarQube exact-commit checks]
    Quality --> QualityPassed{Quality passed?}
    QualityPassed -->|Yes| Summary[Generate factual changed-file/commit summary]
    QualityPassed -->|No| QualityReview{review_before_validation or finding policy?}

    QualityReview -->|Fix| Remediate
    QualityReview -->|Ignore findings| QualityLoop[Remain at quality review]
    QualityReview -->|Recheck| Quality
    QualityReview -->|Close| Failed
    QualityReview -->|Remediation limit| Failed

    Summary --> Final[completion_decision interrupt]
    Final -->|Skip PR| CompleteNoPR([Completed without PR])
    Final -->|Create PR| VerifySha[Verify remote feature-branch SHA]
    VerifySha --> CreatePR[Create PR to selected existing target branch]
    CreatePR --> CompletePR([Completed with PR])
```

**Important journeys:**

1. **Jira-to-plan:** ticket, repository, branch, stack, context evidence, architecture, and plan approval.
2. **Plan-to-code:** architecture approval resumes LangGraph, then creates a task plan and runs a developer agent.
3. **Code review:** optional implementation review or code approval is digest-bound. Manual edits require revalidation.
4. **Validation/remediation:** tests execute target-profile commands. Failures can trigger bounded remediation, but a fresh code review applies before another push.
5. **Delivery:** only approved feature branches are pushed. GitHub CI and SonarQube validate the exact commit.
6. **Final delivery:** engineers can finish without a PR or choose an existing target branch for an optional PR. The system does not merge or deploy.

---

## 5. Component and Service Interaction Diagram

```mermaid
flowchart LR
    subgraph Angular["Angular frontend"]
        Root[AppComponent]
        Routes[App routes<br/>empty route table]
        Hub[WorkspaceHubComponent]
        Integration[IntegrationManagerComponent]
        Floating[FloatingWorkbenchComponent]
        Pipe[MarkdownPipe]
        Http[HttpClient]
        MFE[Custom elements<br/>context-inspector, code-editor, run-metrics]

        Root --> Routes
        Root --> Hub
        Root --> Floating
        Root --> Pipe
        Root --> Http
        Root --> MFE
        Hub --> Integration
        Hub --> Http
    end

    subgraph Backend["FastAPI backend"]
        Authorize[authorize dependency]
        Legacy[Developer route handlers]
        V1[V2 APIRouter /api/v1]
        Store[RunStore]
        Graph[LangGraph graph]
        CopilotSvc[CopilotService]
        StackSvc[Stack registry]
        ContextSvc[Context collector]
        Config[Integration and settings config]
        Engine[V2 file engine]

        Authorize --> Legacy
        Authorize --> V1
        Legacy --> Store
        Legacy --> Graph
        Legacy --> CopilotSvc
        Legacy --> StackSvc
        Legacy --> ContextSvc
        Graph --> CopilotSvc
        V1 --> Engine
        V1 --> Config
    end

    Http -->|Bearer HTTP| Authorize
    Store -->|SQLAlchemy async offload| Rel[(Run and profile database)]
    Store --> CP[(LangGraph SQLite checkpoints)]
    Engine --> JSON[(V2 JSON artifacts)]
    Config --> Secrets[(Secret/config vault)]
```

**Verified frontend modules and state:**

- `AppComponent` owns active module state, selected ticket/repository/target/branch/model, run state, events, diffs, manual edits, chat, approval state, and polling.
- `WorkspaceHubComponent` owns architecture drafts, QA investigation, knowledge search/index, workflow plans, usage estimates, and settings UI.
- `IntegrationManagerComponent` reads/updates connector configuration and tests connections.
- `FloatingWorkbenchComponent` is a presentation/workbench component for floating workflow interaction.
- `MarkdownPipe` renders Markdown text.
- Custom elements registered in `main.ts` provide context inspection, Monaco code editing, and execution metrics.
- No external state-management package or Angular route guard is present.

---

## 6. API and Data Flow

```mermaid
flowchart TB
    subgraph FrontendRequests["Synchronous Angular requests"]
        Poll[Every 2.5 s: run snapshot + incremental events]
        Connect[Health, profile, Jira, repositories, stacks]
        Actions[Start, cancel, chat, steer, approve, edit, diff]
        V1[Architecture, QA, knowledge, settings, workflow plans]
    end

    subgraph FastAPI["FastAPI routes"]
        Core[Core routes /health /api/...]
        V1Router[V1 router /api/v1/...]
    end

    subgraph CoreStores["Developer data"]
        RunRows[(runs)]
        Sections[(run state sections)]
        Events[(event timeline)]
        Chat[(chat history)]
        Usage[(Copilot usage)]
        Profile[(engineer profile)]
        Checkpoints[(LangGraph checkpoints)]
        Workspace[(Git workspace)]
    end

    subgraph V1Stores["V2 file-backed data"]
        Drafts[(architecture/*.json)]
        QA[(qa/*.json)]
        Knowledge[(knowledge/index.json)]
        Jobs[(index_jobs/*.json)]
        Plans[(plans/*.json)]
        Multi[(multi/*.json)]
        Preferences[(preferences/*.json)]
    end

    Poll --> Core
    Connect --> Core
    Actions --> Core
    V1 --> V1Router

    Core --> RunRows
    Core --> Sections
    Core --> Events
    Core --> Chat
    Core --> Usage
    Core --> Profile
    Core --> Checkpoints
    Core --> Workspace

    V1Router --> Drafts
    V1Router --> QA
    V1Router --> Knowledge
    V1Router --> Jobs
    V1Router --> Plans
    V1Router --> Multi
    V1Router --> Preferences

    Core -. asynchronous task .-> GraphTask[LangGraph workflow task]
    GraphTask --> Core
    V1Router -. async task .-> IndexTask[Confluence/GitHub indexing job]
    IndexTask --> Knowledge
```

### Principal API groups

| API group | Verified endpoints and purpose |
|---|---|
| Connection | `GET /health`, `GET /api/readiness`, `GET /api/profile`, `PUT /api/profile`, `GET /api/copilot/models`, `GET /api/copilot/usage` |
| Jira | `GET /api/jira/issues/{issue_key}`, `GET /api/jira/my-issues` |
| Repository | `GET /api/repositories`, targets, stack detection, branches, branch checks and summaries |
| Developer workflows | `POST /api/workflows`, workflow snapshot/events/context/diff, cancel, approval, chat, steer, recheck and edit APIs |
| Figma | `POST /api/figma/preview`, `POST /api/figma/import` |
| Architecture V1 | Templates, draft CRUD, approval, export, Mermaid diagram render, Jira publishing |
| Knowledge V1 | Document indexing, stats/search, Jira indexing, GitHub/Confluence sync, evidence-grounded answer |
| QA V1 | Investigation creation/history and optional Copilot review |
| Settings/usage V1 | Integration configuration/tests, health summary, estimate settings and estimate calculation |
| Workflow center | Stage plans, stage decisions, unified summary and multi-run status |

### Synchronous versus asynchronous communication

| Communication | Classification | Evidence |
|---|---|---|
| Angular HTTP calls and API responses | Synchronous request/response | `HttpClient`, `firstValueFrom`, REST routes |
| Run-status polling | Synchronous polling | interval every 2.5 seconds, incremental `events?after=` |
| GitHub/Jira/Sonar HTTP calls | Synchronous within async backend tasks | `httpx.AsyncClient` awaits |
| LangGraph workflow | Asynchronous backend task | `asyncio.create_task(execute())`, state streaming/checkpoints |
| Enterprise knowledge indexing | Asynchronous background task | queued job plus `asyncio.create_task` |
| Copilot SDK/CLI agent call | Asynchronous but awaited by workflow node | `run_agent()` returns before the node continues |
| Human approval | Asynchronous checkpoint | LangGraph `interrupt()` pauses and later `Command(resume=...)` resumes |
| Database writes | Asynchronous API method using thread-offloaded SQLAlchemy | `asyncio.to_thread` around SQLAlchemy transaction |

### Data flow rules

- API request schemas validate and normalize the browser payload before service calls.
- Run state is split by the relational store into run attributes and named state sections.
- LangGraph state is persisted by `AsyncSqliteSaver`; the run store also owns the frontend-facing phase and event timeline.
- Agent prompts receive Jira story, architecture, tasks, repository context, stack guidance, Figma context, and collected evidence.
- Diffs and manual edits operate on the resolved repository workspace and are bounded by the approved scope.
- In mock mode, GitHub/Jira/Sonar/Copilot connectors return or simulate demo behavior and no corporate write operations are intended.

---

## 7. Authentication and Authorization

```mermaid
sequenceDiagram
    autonumber
    participant U as Engineer
    participant B as Angular
    participant F as FastAPI authorize()
    participant C as API handler
    participant GH as GitHub
    participant J as Jira
    participant S as SonarQube
    participant COP as Copilot

    U->>B: Enter API URL and API token
    B->>B: Store token in sessionStorage
    B->>F: GET /health with Authorization Bearer token
    alt Mock mode
        F-->>B: Allowed without configured API token
    else Real mode and API token missing
        F-->>B: HTTP 503 configure API_TOKEN
    else Real mode and wrong token
        F-->>B: HTTP 401 valid bearer required
    else Real mode and valid token
        F-->>B: Health success
    end

    B->>F: API calls include Bearer header
    F->>F: HMAC compare_digest with API_TOKEN
    alt Authorized
        F->>C: Dispatch route
    else Unauthorized
        F-->>B: HTTP 401
    end

    C->>GH: Access token/PAT or GitHub App installation token
    GH-->>C: Permission evidence
    C->>J: Basic or bearer Jira authentication
    J-->>C: Ticket visibility
    C->>S: HTTP Basic Sonar token
    S-->>C: Project/quality gate evidence
    C->>COP: Copilot CLI login or configured GitHub token
    COP-->>C: Agent response

    Note over C,GH: Route-level authorization
    C->>C: Validate repository organization and approved registry
    C->>C: Validate feature-branch prefix and branch existence
    C->>C: Validate approval type, digest and manual-edit state
    C->>C: Require separate human decision for publish/PR/remediation
```

**Authentication characteristics:**

- Frontend/API authentication is one optional or required local bearer token, configured by `API_TOKEN`.
- `/health` is excluded from the bearer dependency.
- In real mode, missing `API_TOKEN` produces HTTP 503; wrong bearer credentials produce HTTP 401.
- V1 routes inherit the same global `authorize()` dependency.
- Secret-backed connector settings are not returned to the browser and are stored in the OS keyring or an encrypted local vault.
- GitHub, Jira, SonarQube, Copilot, Confluence, Dynatrace, Figma and RAG integrations use separate credentials.
- There is no production SSO, multi-user RBAC, or claimed enterprise identity boundary. The README explicitly states a single trusted operator/worker deployment.

**Authorization and safety gates verified in source:**

- Jira/repository/branch/stack request validation.
- GitHub organization boundary enforcement.
- Optional central repository registry approval.
- Working branch prefix restrictions.
- Scope constraints and workspace digest binding for code approval.
- Draft approval before document export or Jira publishing.
- Explicit authorization acknowledgement before knowledge indexing.
- Human `interrupt()` checkpoints for architecture, implementation review, code approval, quality review, and final PR decision.
- `code_approval` requires an exact review digest and no dirty manual edits.
- Published quality checks verify exact pushed SHA and Sonar analysis/branch evidence.
- Final PR creation checks the remote feature branch SHA again.

---

## 8. External Integrations and Configuration

| Integration | Verified use | Configuration |
|---|---|---|
| GitHub | Repository discovery, branches, workspace preparation, commits, feature-branch push, CI/check/status reads, optional PR | `GITHUB_TOKEN` or GitHub App fields, `GITHUB_API_URL`, `GITHUB_ORGANIZATION` |
| Jira | Assigned issues, story retrieval, Jira API publishing, comments | `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `JIRA_AUTH_TYPE`, `JIRA_API_VERSION` |
| SonarQube | Project existence, exact branch/commit quality gate, findings | `SONAR_URL`, `SONAR_TOKEN`, per-repository/project key |
| GitHub Copilot | Architect/developer/remediation/read-only review agents and model discovery | Copilot CLI login or `COPILOT_GITHUB_TOKEN` |
| Figma | REST frame preview or offline snapshot import | `FIGMA_ACCESS_TOKEN` |
| Confluence | Opt-in workspace synchronization to knowledge index | `CONFLUENCE_URL`, `CONFLUENCE_API_TOKEN`, email/auth type |
| Dynatrace | Exact problem lookup for QA investigations | `DYNATRACE_URL`, `DYNATRACE_API_TOKEN` |
| RAG embeddings | Optional OpenAI-compatible embeddings; BM25 is the fallback | `RAG_EMBEDDING_API_URL`, `RAG_EMBEDDING_MODEL`, `RAG_EMBEDDING_API_KEY` |
| RagOnDocs | Optional external chat service configuration (ingestion remains external) | `RAG_SERVICE_URL`, `RAG_SERVICE_TOKEN`, `RAG_TIMEOUT_SECONDS` |
| PostgreSQL | Optional workflow journal; checkpoints remain SQLite | `DATABASE_URL` plus `requirements-postgres.txt` |

Runtime controls include mock mode, workspace/run/checkpoint paths, command/agent/CI timeouts and polling, remediation limits, Sonar mode, CI required checks, repository registry policy, and branch/stack configuration.

Repository target policy is read from `config/repositories.json`, with an example in `config/repository.example.json`. Stack profiles are loaded from `stacks/*.json`. Docker Compose sets demo mode and mounted data/workspace volumes. The Nginx frontend proxies `/api` and `/health`; direct Angular development uses `proxy.conf.json`.
