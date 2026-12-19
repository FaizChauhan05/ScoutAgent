import json
import os
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.agent import build_role_package, evaluate_batch, evaluate_candidate
from backend.db import (
    create_application,
    create_role,
    delete_evaluation,
    delete_role,
    get_role,
    init_db,
    list_candidates_for_role,
    list_roles,
    save_evaluation_result,
    set_application_status,
    update_evaluation_stage,
)
from backend.parser import extract_text_from_bytes
from backend.schema import CandidateEvaluation, RolePackage, RoleRubric, RubricWeights

app = FastAPI(title="ScoutAgent API", version="2.0.0")
init_db()

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

AGENT_TRACES = deque(maxlen=50)


def record_trace(action: str, duration_ms: int, meta: dict):
    AGENT_TRACES.appendleft({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "action": action,
        "duration_ms": duration_ms,
        **meta,
    })


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


VALID_RECRUITER_STAGES = {"New", "Shortlisted", "Interview Scheduled", "Rejected"}


class RolePackageRequest(BaseModel):
    jd_text: str


class StageUpdateRequest(BaseModel):
    stage: str
    note: str | None = None


# --- Frontend Page Routes ---
@app.get("/")
@app.get("/candidate-screening")
def serve_candidate_screening():
    return FileResponse(FRONTEND_DIR / "candidate_screening.html")


@app.get("/role-portals")
def serve_role_portals():
    return FileResponse(FRONTEND_DIR / "role_portals.html")


@app.get("/agent-detail")
def serve_agent_detail():
    return FileResponse(FRONTEND_DIR / "agent_detail.html")


# --- Health & Telemetry ---
@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.get("/api/agent-telemetry")
def get_agent_telemetry():
    return {
        "primary_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "recent_runs": list(AGENT_TRACES),
    }


# --- Role Management (SQLite) ---
@app.get("/api/roles")
def api_list_roles():
    return list_roles()


@app.get("/api/roles/{role_id}")
def api_get_role(role_id: int):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    return role


@app.post("/api/role-package")
def api_role_package(payload: RolePackageRequest):
    if not payload.jd_text.strip():
        raise HTTPException(status_code=400, detail="jd_text cannot be empty")
    t0 = time.perf_counter()
    try:
        result = build_role_package(payload.jd_text)
        data = result.model_dump()
        role_id = create_role(payload.jd_text, data)
        data["id"] = role_id
        duration_ms = round((time.perf_counter() - t0) * 1000)
        record_trace(
            action="build_role_package",
            duration_ms=duration_ms,
            meta={
                "role_id": role_id,
                "role_title": result.rubric.role_title,
                "must_have_count": len(result.rubric.must_have_skills),
                "nice_to_have_count": len(result.rubric.nice_to_have_skills),
                "platform_count": len(result.recommended_platforms),
            },
        )
        return data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to build role package: {e}")


# --- Event-Driven Screening Worker ---
def _process_single_application(
    eval_id: int,
    role_title: str,
    filename: str,
    resume_text: str,
    rubric: RoleRubric,
    blind_mode: bool,
    weights: RubricWeights,
):
    set_application_status(eval_id, "processing")
    t0 = time.perf_counter()
    try:
        evaluation = evaluate_candidate(
            resume_text=resume_text,
            rubric=rubric,
            filename=filename,
            blind_mode=blind_mode,
            weights=weights,
        )
        eval_dict = evaluation.model_dump()
        save_evaluation_result(eval_id, eval_dict)
        duration_ms = round((time.perf_counter() - t0) * 1000)
        record_trace(
            action="evaluate_batch",
            duration_ms=duration_ms,
            meta={
                "role_title": role_title,
                "batch_size": 1,
                "blind_mode": blind_mode,
                "unverified_quotes": evaluation.unverified_quote_count,
                "dealbreakers_triggered": len(evaluation.triggered_dealbreakers),
                "candidates": [
                    {
                        "name": evaluation.candidate_name,
                        "score": evaluation.overall_score,
                        "verdict": evaluation.verdict,
                        "unverified_quotes": evaluation.unverified_quote_count,
                        "dealbreakers": len(evaluation.triggered_dealbreakers),
                    }
                ],
            },
        )
    except Exception as e:
        set_application_status(eval_id, "failed", str(e))


@app.post("/api/roles/{role_id}/screen", status_code=202)
async def api_queue_role_screening(
    role_id: int,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    blind_mode: bool = Form(True),
    must_have_weight: float = Form(0.70),
    nice_to_have_weight: float = Form(0.30),
    dealbreaker_penalty: int = Form(25),
):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    rubric = RoleRubric.model_validate(role["rubric"])
    weights = RubricWeights(
        must_have_weight=must_have_weight,
        nice_to_have_weight=nice_to_have_weight,
        dealbreaker_penalty=dealbreaker_penalty,
    )

    queued_ids = []
    for f in files:
        raw_bytes = await f.read()
        filename = f.filename or "resume.txt"
        try:
            text = extract_text_from_bytes(filename, raw_bytes)
        except Exception:
            continue
        if not text.strip():
            continue
        eval_id = create_application(role_id, filename)
        queued_ids.append(eval_id)
        background_tasks.add_task(
            _process_single_application,
            eval_id,
            role["role_title"],
            filename,
            text,
            rubric,
            blind_mode,
            weights,
        )

    if not queued_ids:
        raise HTTPException(status_code=400, detail="No readable resume text found in uploaded files")

    return {"role_id": role_id, "queued_count": len(queued_ids), "application_ids": queued_ids}


@app.get("/api/roles/{role_id}/candidates")
def api_list_role_candidates(role_id: int):
    if not get_role(role_id):
        raise HTTPException(status_code=404, detail="Role not found")
    return list_candidates_for_role(role_id)


@app.delete("/api/roles/{role_id}")
def api_delete_role(role_id: int):
    if not delete_role(role_id):
        raise HTTPException(status_code=404, detail="Role not found")
    return {"deleted": True, "role_id": role_id}


@app.patch("/api/evaluations/{eval_id}/stage")
def api_update_evaluation_stage(eval_id: int, payload: StageUpdateRequest):
    if payload.stage not in VALID_RECRUITER_STAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid stage. Must be one of: {', '.join(sorted(VALID_RECRUITER_STAGES))}",
        )
    if not update_evaluation_stage(eval_id, payload.stage, payload.note):
        raise HTTPException(status_code=404, detail="Evaluation not found")
    return {
        "id": eval_id,
        "recruiter_stage": payload.stage,
        "recruiter_note": payload.note,
    }


@app.delete("/api/evaluations/{eval_id}")
def api_delete_evaluation(eval_id: int):
    if not delete_evaluation(eval_id):
        raise HTTPException(status_code=404, detail="Evaluation not found")
    return {"deleted": True, "eval_id": eval_id}


@app.post("/api/seed-demo")
def api_seed_demo():
    jd_text = (
        "We are hiring a Junior AI Engineer (0-2 years) to build reliable LLM-powered backend "
        "workflows in Python and FastAPI. Must-have skills: Python, FastAPI, LLM APIs / Prompt "
        "Engineering, SQL, and Git & Testing. Nice-to-have: RAG / Vector Databases and Docker. "
        "Dealbreaker: No hands-on Python project or production code."
    )
    role_package = {
        "rubric": {
            "role_title": "Junior AI Engineer",
            "must_have_skills": [
                "Python",
                "FastAPI",
                "LLM APIs / Prompt Engineering",
                "SQL",
                "Git & Testing",
            ],
            "nice_to_have_skills": [
                "RAG / Vector Databases",
                "Docker",
            ],
            "dealbreakers": [
                "No hands-on Python project or production code",
            ],
            "experience_level": "Junior (0-2 yrs)",
        },
        "linkedin_post": (
            "We're hiring a Junior AI Engineer to ship reliable, evidence-grounded LLM workflows.\n\n"
            "You'll work directly with Python, FastAPI, SQL, and modern LLM APIs—turning prototypes "
            "into tested production services.\n\n"
            "If you've built real Python projects with RAG, prompt evaluation, or clean API design, "
            "we'd love to see your work. Apply now!"
        ),
        "concise_job_board_post": (
            "Junior AI Engineer (0-2 yrs) | Remote/Hybrid\n"
            "Stack: Python, FastAPI, SQL, LLM APIs, Git/pytest\n"
            "Bonus: RAG/vector databases, Docker\n"
            "Requirement: At least one hands-on Python project with working code."
        ),
        "recommended_platforms": [
            {
                "platform": "Wellfound (AngelList)",
                "reason": "Strong pool of early-career Python & AI builders targeting high-ownership startups.",
            },
            {
                "platform": "YC Work at a Startup",
                "reason": "High-signal applicants experienced with LLM APIs, rapid prototyping, and FastAPI.",
            },
            {
                "platform": "LinkedIn Jobs",
                "reason": "Broad reach for recent CS graduates and junior ML/backend engineers.",
            },
            {
                "platform": "GitHub / AI Communities",
                "reason": "Attracts candidates with verifiable repositories, notebooks, and shipped side projects.",
            },
        ],
    }

    role_id = create_role(jd_text, role_package)

    demo_candidates = [
        (
            "priya_nair_resume.pdf",
            {
                "candidate_name": "Priya Nair",
                "candidate_email": "priya.nair@example.com",
                "overall_score": 93,
                "verdict": "Strong Interview",
                "one_line_summary": "Built and deployed a FastAPI RAG assistant in Python with pytest coverage, SQL logging, and Dockerized CI.",
                "past_experience_summary": [
                    "AI Engineering Intern at Northstar Docs (2025): Built a FastAPI document Q&A service using OpenAI/Gemini structured outputs and PostgreSQL.",
                    "Undergraduate Research Assistant (2024): Implemented a hybrid BM25 + pgvector retrieval pipeline evaluated against 200 golden queries.",
                    "Open-source contributor: Added pytest integration tests and GitHub Actions linting for a Python PDF extraction CLI.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Python",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Built a FastAPI document Q&A service in Python 3.12 processing 1,500+ PDFs weekly.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "FastAPI",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Designed REST endpoints and background workers with FastAPI and Pydantic v2 validation.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "LLM APIs / Prompt Engineering",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Implemented structured JSON prompting with retry fallbacks, cutting malformed outputs by 82%.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "SQL",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Wrote indexed PostgreSQL queries to store prompt traces, latency, and feedback labels.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Git & Testing",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Maintained pytest unit tests for parsing helpers and PR workflows on GitHub.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "RAG / Vector Databases",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Shipped hybrid pgvector + keyword search improving top-5 recall from 0.64 to 0.89.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Docker",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Containerized API and worker services using multi-stage Dockerfiles for staging deploys.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["Limited end-to-end load testing and mock-based LLM integration test coverage."],
                "interview_questions": [
                    "Walk through how you measured the 0.64 to 0.89 recall improvement on your hybrid pgvector pipeline—how did you prevent leakage in your 200 golden queries?",
                    "When you reduced malformed LLM outputs by 82%, what failure modes persisted and how did your fallback logic handle them?",
                    "How would you structure automated pytest integration tests for FastAPI endpoints that call an external LLM API without hitting rate limits?",
                ],
                "outreach_email": (
                    "Hi Priya,\n\n"
                    "We reviewed your application for the Junior AI Engineer role and were really impressed by "
                    "your FastAPI document Q&A work and pgvector evaluation pipeline at Northstar Docs.\n\n"
                    "We'd love to invite you to a 45-minute technical chat this week to dive into your RAG architecture "
                    "and structured-output reliability work. Could you share a couple of times that work for you?\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Priya,\n\n"
                    "Thank you for taking the time to apply for the Junior AI Engineer role. We appreciate you sharing "
                    "your work and will keep your profile in mind for future openings.\n\n"
                    "Best wishes,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "devon_brooks_resume.pdf",
            {
                "candidate_name": "Devon Brooks",
                "candidate_email": "devon.brooks@example.com",
                "overall_score": 57,
                "verdict": "Human Review",
                "one_line_summary": "Solid Python/SQL scripting and Docker basics, but lists LLM/RAG buzzwords without concrete project evidence.",
                "past_experience_summary": [
                    "Junior Data Analyst at Harbor Logistics (2024–2025): Built weekly SQL reports and Python pandas cleanup scripts.",
                    "Bootcamp Capstone (2024): Created a simple Flask tracker app with SQLite and basic Docker Compose setup.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Python",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Automated weekly CSV ingestion and reporting using Python and pandas.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "FastAPI",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Skills: Python, FastAPI, Flask, LangChain, RAG, LLMs, Prompt Engineering.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "LLM APIs / Prompt Engineering",
                        "tier": "must_have",
                        "status": "missing",
                        "evidence_quote": "Built enterprise multi-agent RAG copilot serving 10,000 daily users.",
                        "quote_verified": False,
                    },
                    {
                        "skill": "SQL",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Authored recurring PostgreSQL reporting queries across 4 operations tables.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Git & Testing",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Used Git for version control across team capstone repository.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "RAG / Vector Databases",
                        "tier": "nice_to_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Docker",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Packaged capstone Flask app and database with Docker Compose for local demos.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": [
                    "Keyword stuffing: FastAPI, LangChain, and RAG appear only in the Skills header with no project usage.",
                    "1 unverified evidence quote flagged for manual recruiter review.",
                ],
                "key_gaps": ["No verified FastAPI or LLM API project", "No automated testing mentioned"],
                "interview_questions": [
                    "Your resume lists FastAPI, LangChain, and RAG under Skills—can you walk us through a specific repository or script where you used them?",
                    "How did you validate data quality in your Harbor Logistics Python pipelines, and do you have experience writing pytest suites?",
                    "Tell us about a real prompt or API call you wrote: how did you handle timeouts, retries, or bad responses?",
                ],
                "outreach_email": (
                    "Hi Devon,\n\n"
                    "Thanks for applying to the Junior AI Engineer role. Your SQL and Python automation experience "
                    "at Harbor Logistics stood out, and we'd like to schedule a quick 20-minute screen to learn more "
                    "about your hands-on FastAPI and LLM project work.\n\n"
                    "Please share two times that work for you this week.\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Devon,\n\n"
                    "Thank you for applying to the Junior AI Engineer position. While we were impressed by your data "
                    "automation work, we're looking for stronger hands-on evidence in FastAPI and production LLM APIs "
                    "right now. We'd encourage you to keep building and reapply in the future.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 1,
            },
        ),
        (
            "jordan_patel_resume.txt",
            {
                "candidate_name": "Jordan Patel",
                "candidate_email": "jordan.patel@example.com",
                "overall_score": 18,
                "verdict": "Low Fit",
                "one_line_summary": "Background is in marketing analytics and no-code dashboards with no hands-on Python code; dealbreaker triggered.",
                "past_experience_summary": [
                    "Marketing Operations Specialist at BrightCart (2023–2025): Managed CRM workflows, Looker Studio dashboards, and SQL exports.",
                    "Self-paced coursework (2025): Completed introductory ChatGPT prompting workshops for copywriting.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Python",
                        "tier": "must_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "FastAPI",
                        "tier": "must_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "LLM APIs / Prompt Engineering",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Completed introductory ChatGPT prompting workshops for marketing copywriting.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "SQL",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Wrote SQL queries to export campaign funnel metrics into Looker Studio.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Git & Testing",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Collaborated with web engineers using GitHub issues for tracking releases.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "RAG / Vector Databases",
                        "tier": "nice_to_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Docker",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Ran prebuilt analytics containers locally with Docker Desktop for reporting.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": ["No hands-on Python project or production code"],
                "red_flags": ["No coding repositories, Python projects, or backend API experience listed."],
                "key_gaps": ["Python programming", "FastAPI / backend services", "Programmatic LLM API integration"],
                "interview_questions": [
                    "Have you built any standalone Python scripts or APIs outside of no-code tools that aren't listed on your resume?",
                    "How comfortable are you moving from SQL analytics and UI-based prompting into writing tested backend Python services?",
                    "Which engineering project are you currently working on to bridge the gap into AI engineering?",
                ],
                "outreach_email": (
                    "Hi Jordan,\n\n"
                    "Thank you for your interest in the Junior AI Engineer role. Before moving forward, could you share "
                    "a link to any hands-on Python code or GitHub projects you've built?\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Jordan,\n\n"
                    "Thank you for applying to the Junior AI Engineer role. Your SQL and marketing analytics background "
                    "is strong, but this position requires hands-on Python backend engineering and API development from "
                    "day one. We appreciate your time and wish you the best in your next role.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
    ]

    for filename, evaluation in demo_candidates:
        eval_id = create_application(role_id, filename)
        save_evaluation_result(eval_id, evaluation)

    return {
        "role_id": role_id,
        "role_title": role_package["rubric"]["role_title"],
        "seeded_count": len(demo_candidates),
    }