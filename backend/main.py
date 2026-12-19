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
    get_role,
    init_db,
    list_candidates_for_role,
    list_roles,
    save_evaluation_result,
    set_application_status,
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


class RolePackageRequest(BaseModel):
    jd_text: str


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