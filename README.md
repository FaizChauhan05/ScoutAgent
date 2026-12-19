# ScoutAgent

An evidence-grounded, event-driven AI HR Recruiter & ATS screening workbench built for the SuperKreatives Buildathon.

ScoutAgent turns raw Job Descriptions into weighted evaluation rubrics, screens resumes asynchronously in the background, verifies every LLM-cited quote against the source resume text to prevent hallucinations, and gives recruiters one-click outreach tools.

## Live Demo
- **App:** `https://your-render-url.onrender.com` *(replace after deploying on Render)*
- **Zero-API Demo:** Click **Load demo data** on the Candidate Screening page to seed a sample **Junior AI Engineer** role with 3 pre-evaluated candidates (`Strong Interview`, `Human Review`, and `Low Fit`).

## Key Features
- **Role & Portal Builder (`/role-portals`)** — Paste any raw JD to extract must-have skills, nice-to-have skills, dealbreakers, experience level, recommended job portals, and ready-to-publish LinkedIn and job-board posts.
- **Role-Segregated Candidate Screening (`/candidate-screening`)** — All roles and evaluations persist in SQLite (`roles` and `evaluations` tables). Switch between roles via the header dropdown to keep candidate pipelines cleanly separated.
- **Event-Driven Background Screening** — Uploading PDF or TXT resumes queues jobs via FastAPI `BackgroundTasks` and returns `202 Accepted` immediately; the UI polls status (`queued` → `processing` → `completed` / `failed`) automatically.
- **Anti-Hallucination Guardrails**
  - **Verbatim Quote Verification:** Every `matched` or `partial` skill quote is normalized and substring-checked against the raw resume text; unverified claims are flagged and downgraded to `missing`.
  - **Deterministic Scoring:** Overall 0–100 scores and verdicts are computed in Python (`0.70` must-have / `0.30` nice-to-have, `−25` per dealbreaker)—never invented by the LLM.
- **Recruiter Workflow Tools**
  - **Past Experience Summaries:** 2–4 concise bullets per candidate extracted automatically.
  - **Stage Tracking & Notes:** Persistent recruiter stages (`New`, `Shortlisted`, `Interview Scheduled`, `Rejected`) and 1-line notes.
  - **One-Click Gmail Outreach:** Pre-fills `To` (extracted candidate email with regex fallback), `Subject`, `Body`, and optional HR sender account.
  - **CSV Shortlist Export:** Export the active role's shortlist directly from the browser.
  - **Delete Role / Candidate:** Manage test data directly from the UI.
- **Agent Detail & Telemetry (`/agent-detail`)** — Live view of active model routing (`gemini-3.5-flash-lite`, single-model mode), batch latency, unverified quote counts, execution pipeline stages, system instructions, and output schema.

## Architecture

```text
ScoutAgent/
├── backend/
│   ├── main.py      # FastAPI server, page routes, BackgroundTasks worker, telemetry
│   ├── agent.py     # Gemini structured-output calls, quote verification, deterministic scoring
│   ├── db.py        # SQLite schema & CRUD (roles, evaluations, stages, notes)
│   ├── parser.py    # PyMuPDF / plain-text resume extraction
│   └── schema.py    # Pydantic models (RoleRubric, CandidateEvaluation, etc.)
└── frontend/
    ├── candidate_screening.html
    ├── role_portals.html
    └── agent_detail.html