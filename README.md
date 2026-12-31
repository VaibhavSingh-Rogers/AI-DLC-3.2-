# AI DLC 3.2

AI DLC is a local engineering workspace for Jira intake, source evidence, architecture review, Copilot-assisted implementation, code review, and commit-level delivery verification. The Angular frontend uses an authenticated FastAPI worker. LangGraph coordinates human approvals. SQLAlchemy stores workflow history and the workspace display profile. The Monaco editor loads on demand with the normal frontend dependencies.

## Prerequisites and startup

Use Python 3.12, Node 20.19 or Node 22, Git, and the JDK or language runtimes your target repositories require. Use approved Python and npm registries and connect to your organization's VPN when necessary. Copy `.env.example` to `.env` and start in demo mode.

| Terminal | Windows PowerShell | Linux or macOS |
| --- | --- | --- |
| Backend | `powershell -ExecutionPolicy Bypass -File .\start-backend.ps1` | `bash start-backend.sh` |
| Frontend | `powershell -ExecutionPolicy Bypass -File .\start-frontend.ps1` | `bash start-frontend.sh` |

Open [http://localhost:4200](http://localhost:4200). The API defaults to [http://127.0.0.1:8000](http://127.0.0.1:8000). Check `GET /health` for mode and `GET /api/readiness` for integration configuration. Demo mode runs a simulated workflow with no corporate write operations. For real work, set `MOCK_MODE=false` and a strong local `API_TOKEN`, then enter that bearer token at connection.

## Configuration

| Integration | Environment settings and behavior |
| --- | --- |
| GitHub | Set `GITHUB_TOKEN` or the GitHub App installation fields. Use an identity scoped to approved repositories. Repository and context reads need Contents access, existing CI needs Actions/Checks/Statuses read, and publication and optional PRs require their respective write access. `GITHUB_ORGANIZATION` controls the organization boundary. `config/repositories.json` configures approved modules and per-repository overrides. |
| Jira | Set `JIRA_BASE_URL`, `JIRA_API_TOKEN`, `JIRA_AUTH_TYPE`, `JIRA_API_VERSION` and, for Basic authentication, `JIRA_EMAIL`. Use the Jira base URL without the REST route. |
| Copilot | Sign in to Copilot CLI or supply `COPILOT_GITHUB_TOKEN` with Copilot authorization. GitHub repository/API permissions and Copilot identity are configured separately. Use only organizationally approved models. |
| SonarQube and CI | Set `SONAR_URL` and `SONAR_TOKEN` for existing branch analysis. Leave `SONAR_PROJECT_KEY` blank for repository-name mapping. Select Auto, Required or Off per run. CI reads the pushed SHA and can require named contexts via `CI_REQUIRED_CHECKS`. The target repository's existing CI must run for the feature branch before final delivery. |
| Confluence and Figma | Configure them in Settings. Use approved Confluence origins and read permissions. For Figma, confirm selected REST frames, or upload scoped offline CSS, SVG or JSON with optional paired PNG files. |
| RagOnDocs and Dynatrace | Configure approved service URLs and tokens. RagOnDocs is optional per story. Dynatrace QA investigation takes an explicit problem ID. Ingestion for the external RagOnDocs service remains with its owning team. |

Keep real credentials in local secret configuration. `.env.example` lists supported environment controls. Integration Manager supports local configuration and connection checks. Protected repository paths and working-branch rules still apply.

## Workflow and architecture

The Developer workspace flows through Jira intake, linked evidence, architecture approval, implementation, review, local validation, pre-push approval, feature-branch publication, exact-commit CI and SonarQube checks, and an optional PR decision. Acknowledging a finding preserves the quality outcome. Code remediation requires a fresh code review before the next push. Merge and deployment remain manual.

- **Frontend** — `frontend/` contains the Angular application and local Context Intelligence, Monaco and Execution Timings modules. Select Light or Midnight in Settings. The local Profile section changes the sidebar display identity. The approver field records the identity entered for that specific approval.
- **Worker** — `app/` contains integration clients, stack profiles, evidence retrieval and the approval-gated LangGraph workflow. `stacks/` defines build and test profiles. `config/` defines target policy and integration defaults.
- **Review** — Open a file in the changed-file explorer to see line counts and navigate changes. Change the view to Unified, Side by side or Full file; use Float or Fullscreen for more space. The proposed code can be edited at review checkpoints and must pass validation again when required. Published comparisons use the exact commit. Large and binary files use bounded previews.
- **Context** — Repository, blob, tree, raw, commit and PR links from Jira can resolve against authorized GitHub repositories within the organization boundary. Exact ref and file failures appear in the source evidence. Refresh before approving the plan to retry retrieval. A changed source package triggers a revised plan for review.
- **API** — See `/openapi.json` and `/docs` with API authorization. Postman examples are under `postman/`. The optional RagOnDocs client uses the existing `/api/v1/chat` API.

## Database and migration

SQLite is the default journal. For PostgreSQL, install `requirements-postgres.txt` and set `DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST/DB`. PostgreSQL holds the workflow journal and local profile. `WORKFLOW_DB_PATH` still points to the SQLite LangGraph checkpoint file.

Before upgrading, stop the worker and back up the journal, checkpoints and workspaces. Keep the existing paths and database connection. Run `python -m alembic upgrade head` in the backend environment. The profile migration adds a table and preserves existing run data. The default display name is **Engineer** until changed. Existing reviewer identities stay with their approval records.

For an original JSON-payload SQLite journal, the relational migration copies legacy rows in the same database. To import a 3.0 SQLite journal into PostgreSQL, configure the destination and run `python -m scripts.import_legacy_journal /path/to/backup.sqlite3`. The importer skips existing destination run IDs. Keep the original checkpoint file and authorized working directories separately.

## Validation

```bash
python -m pytest -q
python -m pytest -q tests/test_v31_regressions.py tests/test_v32_release.py
cd frontend
npm ci
npm run build
npm run build:microfrontends
npm test
```

The built-in Mermaid-subset preview renders SVG locally. PNG conversion requires optional CairoSVG and its Cairo runtime.

For a corporate pilot, verify the real GitHub and Jira permissions, exact Sonar analysis state, Codex-independent Copilot authentication, target repository tools, and both themes. The supplied DAE-45 regression simulates the GitHub API for the linked OpenAPI YAML on its original branch.

## Local deployment

`docker compose up --build` launches the demo at [http://localhost:4200](http://localhost:4200). For local PostgreSQL, start `docker compose --profile postgres up -d postgres` and point a configured backend at that database. The repository targets a single trusted operator and worker. Use only approved environments for corporate execution. Multi-tenant hosting, cross-machine worker orchestration and Azure deployment are outside this release.

## Windows application package

The Windows package runs the existing application on the local machine and opens it in the default browser. It includes the Python runtime, backend, Angular frontend, stack profiles and agent definitions. The application executable must be distributed with its entire `dist\AI-DLC` folder; it is not a standalone single-file executable.

To build on Windows, use the project's supported Python 3.12 and Node versions, install the backend dependencies from `requirements-postgres.txt`, install PyInstaller in the same Python environment, and run `npm ci` in `frontend`. Then run:

```powershell
.\scripts\build-windows.ps1
```

The resulting application is `dist\AI-DLC\AI-DLC.exe`. To also build `dist\installer\AI-DLC-Setup.exe`, install Inno Setup 6 and supply its compiler path with `-InnoSetup "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"` if `ISCC.exe` is not on `PATH`. The installer is per-user and does not remove user data when uninstalled. Close the application before upgrading.

On first launch, the application creates `%LOCALAPPDATA%\AI-DLC\.env` and prints a unique login token in its console. Enter the token on the connection screen and keep it private. Later, the token can be found as `API_TOKEN` in that file. Keep the console window open while working; press Ctrl+C to stop the server. Configuration, SQLite databases and workspaces are stored under `%LOCALAPPDATA%\AI-DLC` by default; back up this folder before upgrades. The server binds to a dynamically selected loopback port and permits one local instance per user.

The packaged Copilot SDK uses `%LOCALAPPDATA%\AI-DLC\copilot-runtime` as its default runtime cache, separate from other applications. Its first use may download the runtime and requires approved network access. An explicitly configured `COPILOT_CLI_EXTRACT_DIR` is respected. If the Copilot connection test encounters a local permission error, it reports an operation category and numeric OS error codes without exposing credentials or file paths.

End users do not need Python or Node.js to run the bundled application itself. Real workflows still require Git, the tools needed by the selected target repository, approved network access and the relevant service credentials; Copilot also requires its configured authentication and runtime. The app starts in demo mode unless configured otherwise. Sign and validate the installer according to your organization's software distribution policies before wider deployment.

## 3.2 verification

- Angular production and static micro-frontend builds succeeded. The initial bundle exceeds Angular's existing 500 kB warning threshold.
- The frontend unit suite passed all 15 tests. Chromium exercised setup, simulated developer delivery, profile editing, both Monaco themes, changed-block navigation, view switching, floating review, narrow layouts and delayed workflow switching.
- PostgreSQL 16 passed the migration from 3.1, retention of historical approval identities and profile persistence across process restarts.
- The full backend suite reported 185 passing tests, 14 failures also present in the unmodified 3.1 baseline, and 1 skip. The DAE-45 reference fixture passes with a pinned YAML retrieval.
- Live corporate services, the actual DAE-45 ticket, Windows/Citrix execution, Docker builds and a formal page-by-page accessibility audit remain to be verified.
