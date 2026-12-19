# ScoutAgent

An evidence-grounded, event-driven AI HR Recruiter & ATS screening workbench built for the SuperKreatives Buildathon.

ScoutAgent turns raw Job Descriptions into weighted evaluation rubrics, tracks distribution across India job portals, screens resumes asynchronously in the background, verifies every LLM-cited quote against raw resume text to prevent hallucinations, matches candidates across open roles without re-uploading, and gives recruiters one-click outreach tools.

## Live Demo
- **App:** `https://your-render-url.onrender.com` *(replace after deploying on Render)*
- **Zero-API Demo:** Click **Load demo data** on the Dashboard (or Candidate Pipeline) to instantly seed **2 projects** (`ScoutAgent Core v2`, `Recruiter Analytics Platform`), **2 linked roles** (`Junior AI Engineer`, `Engineering Manager`), and **7 pre-evaluated candidates** across India portals — including a cross-role match (`Rohan Kulkarni` → `Engineering Manager`).

## Key Features
- **Dashboard (`/dashboard`)** — Batch screening progress bar (auto-polls while `queued`/`processing`), 6-metric KPI strip (`Total Applied`, `Avg Score`, `Top Score`, `Action Needed`, `Unverified Caught`, `Dealbreakers`), hiring funnel, top missing must-have skills, India portal performance chart, Portal × Role matrix, and Available Roles table.
- **Projects (`/projects`)** — Group related roles under hiring projects (`Hiring`, `Paused`, `Staffed`, `Archived`) with progress bars, clickable role chips, unlinked role assignment, and a `+ New Project` modal.
- **Role & Portals (`/role-portals`)** — Paste a raw JD to extract must-have skills, nice-to-have skills, dealbreakers, experience level, 2–4 recommended portals exclusively from the 6-portal India set (`Naukri.com`, `Hirist`, `Wellfound`, `LinkedIn Jobs`, `Indeed India`, `Foundit`), live **Posted / Mark as Posted** toggles with posting URLs, and 6 portal-tailored job post tabs.
- **Candidate Pipeline (`/candidate-pipeline`)** — Ultra-clean 1-line candidate rows tagged with source portal (`via Naukri.com`, etc. or `Direct Upload`) and cross-role match pills (`↳ Match: <Role>` when overlap ≥ 50%). Includes a drag-and-drop PDF/TXT uploader returning `202 Accepted` via FastAPI `BackgroundTasks`, verdict filter pills, inline stage selector, **Export CSV**, **Delete Role / Candidate**, and a 3-tab slide-over profile drawer:
  - **Overview:** Summary, past experience bullets, dealbreakers, red flags, interview questions, and **Suggested Other Roles** with one-click zero-reupload **Screen for this role**.
  - **Skills & Evidence:** Skill table with expandable verbatim quotes and `Verified` / `Unverified` badges.
  - **Outreach:** One-click Gmail compose links (pre-filling `To` with regex fallback, `Subject`, `Body`, and HR sender `authuser`), rejection draft, and 1-line recruiter note saving.
- **Leaderboard & Compare (`/leaderboard-compare`)** — Ranked `#1`, `#2`, `#3` leaderboard with `#1` highlight badge and checkboxes to compare 2–3 candidates side by side across score, verdict, past experience bullets, skill matrix, red flags, unverified quotes, stage dropdown, and Gmail outreach.
- **Agent Detail (`/agent-detail`)** — Live telemetry (`GET /api/agent-telemetry`) showing single-model Gemini routing (`GEMINI_MODEL`, default `gemini-3.5-flash-lite`), last latency, unverified quotes, dealbreakers, 4-stage execution pipeline, system instructions, and `CandidateEvaluation` Pydantic schema.

### Anti-Hallucination Guardrails
- **Verbatim Quote Verification:** Every `matched` or `partial` skill quote is whitespace-normalized and substring-checked against the raw resume text; unverified claims are flagged and downgraded to `missing`.
- **Deterministic Scoring:** Overall 0–100 scores and verdicts are computed strictly in Python (`0.70` must-have / `0.30` nice-to-have, `−25` per triggered dealbreaker; `Strong Interview` requires score `>= 75` and `0` dealbreakers).

## Project Structure

```text
ScoutAgent/
├── backend/
│   ├── main.py                # FastAPI v3.0 server, page routes, analytics, cross-role matching, BackgroundTasks worker
│   ├── agent.py               # Single-model Gemini structured outputs, 6-portal guardrail, quote verification & scoring
│   ├── db.py                  # SQLite schema, safe ALTER TABLE migrations, CRUD (projects, roles, evaluations)
│   ├── parser.py              # PyMuPDF / plain-text resume extraction
│   ├── schema.py              # Pydantic models (RoleRubric, RolePackage, CandidateEvaluation, SkillMatch)
│   └── test_agent.py          # Agent smoke tests
├── frontend/
│   ├── scoutagent_design_system.md
│   ├── dashboard/
│   │   └── index.html         # 1. Dashboard
│   ├── projects/
│   │   └── index.html         # 2. Projects
│   ├── role_portals/
│   │   └── index.html         # 3. Role & Portals
│   ├── candidate_pipeline/
│   │   └── index.html         # 4. Candidate Pipeline + Profile Drawer
│   ├── leaderboard_compare/
│   │   └── index.html         # 5. Leaderboard & Side-by-Side Compare
│   └── agent_detail/
│       └── index.html         # 6. Agent Detail & Telemetry
├── pyproject.toml
├── requirements.txt
├── uv.lock
├── LICENSE
└── README.md
```

## Page Routes

| Route | Alias | Page |
|---|---|---|
| `/` | `/dashboard` | `frontend/dashboard/index.html` |
| `/projects` | — | `frontend/projects/index.html` |
| `/role-portals` | — | `frontend/role_portals/index.html` |
| `/candidate-pipeline` | `/candidate-screening` | `frontend/candidate_pipeline/index.html` |
| `/leaderboard-compare` | `/compare` | `frontend/leaderboard_compare/index.html` |
| `/agent-detail` | — | `frontend/agent_detail/index.html` |

## API Endpoints

- **Health & Telemetry:** `GET /api/health`, `GET /api/agent-telemetry`
- **Projects:** `GET /api/projects`, `POST /api/projects`, `PATCH /api/projects/{project_id}`, `DELETE /api/projects/{project_id}`, `PATCH /api/roles/{role_id}/project`
- **Roles & Portals:** `GET /api/roles`, `GET /api/roles/{role_id}`, `POST /api/role-package`, `PATCH /api/roles/{role_id}/posted-portals`, `DELETE /api/roles/{role_id}`
- **Screening & Pipeline:** `POST /api/roles/{role_id}/screen` (`202 Accepted`), `GET /api/roles/{role_id}/candidates`, `PATCH /api/evaluations/{eval_id}/stage`, `DELETE /api/evaluations/{eval_id}`
- **Cross-Role Matching:** `GET /api/evaluations/{eval_id}/cross-role-matches`, `POST /api/evaluations/{eval_id}/rescreen-for-role/{target_role_id}` (`202 Accepted`)
- **Analytics:** `GET /api/dashboard-metrics`, `GET /api/roles/{role_id}/metrics`, `GET /api/portal-analytics` (`?role_id=` optional)
- **Demo Seeding:** `POST /api/seed-demo`

## Local Setup

1. **Install dependencies:**
   ```bash
   uv sync
   # or: pip install -r requirements.txt
   ```
2. **Configure environment (`.env`):**
   ```env
   GEMINI_API_KEY=your_gemini_api_key
   GEMINI_MODEL=gemini-3.5-flash-lite
   ```
3. **Run the server:**
   ```bash
   uv run uvicorn backend.main:app --reload
   # or: uvicorn backend.main:app --reload
   ```
4. **Open in browser:** `http://127.0.0.1:8000`

Existing `scoutagent.db` files migrate automatically on startup via safe `ALTER TABLE` statements in `backend/db.py`.

## License
See [LICENSE](LICENSE).
