import json
import os
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from backend.agent import build_role_package, evaluate_batch
from backend.parser import extract_text_from_bytes
from backend.schema import CandidateEvaluation, RolePackage, RoleRubric, RubricWeights

app = FastAPI(title="ScoutAgent API", version="1.0.0")

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

# In-memory ring buffer of recent backend agent executions for /agent-detail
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


# --- API Routes ---
@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.get("/api/agent-telemetry")
def get_agent_telemetry():
    return {
        "primary_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "fallback_model": os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash"),
        "recent_runs": list(AGENT_TRACES),
    }


@app.post("/api/role-package", response_model=RolePackage)
def api_role_package(payload: RolePackageRequest):
    if not payload.jd_text.strip():
        raise HTTPException(status_code=400, detail="jd_text cannot be empty")
    t0 = time.perf_counter()
    try:
        result = build_role_package(payload.jd_text)
        duration_ms = round((time.perf_counter() - t0) * 1000)
        record_trace(
            action="build_role_package",
            duration_ms=duration_ms,
            meta={
                "role_title": result.rubric.role_title,
                "must_have_count": len(result.rubric.must_have_skills),
                "nice_to_have_count": len(result.rubric.nice_to_have_skills),
                "platform_count": len(result.recommended_platforms),
            },
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to build role package: {e}")


@app.post("/api/screen-batch", response_model=list[CandidateEvaluation])
async def api_screen_batch(
    files: list[UploadFile] = File(...),
    rubric_json: str = Form(...),
    blind_mode: bool = Form(False),
    must_have_weight: float = Form(0.70),
    nice_to_have_weight: float = Form(0.30),
    dealbreaker_penalty: int = Form(25),
):
    try:
        rubric = RoleRubric.model_validate(json.loads(rubric_json))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid rubric_json: {e}")

    weights = RubricWeights(
        must_have_weight=must_have_weight,
        nice_to_have_weight=nice_to_have_weight,
        dealbreaker_penalty=dealbreaker_penalty,
    )

    resumes: list[tuple[str, str]] = []
    for f in files:
        raw_bytes = await f.read()
        try:
            text = extract_text_from_bytes(f.filename or "resume.txt", raw_bytes)
        except Exception:
            continue
        if text.strip():
            resumes.append((f.filename or "resume.txt", text))

    if not resumes:
        raise HTTPException(status_code=400, detail="No readable resume text found in uploaded files")

    t0 = time.perf_counter()
    try:
        results = evaluate_batch(resumes, rubric, blind_mode=blind_mode, weights=weights)
        duration_ms = round((time.perf_counter() - t0) * 1000)

        total_quotes = sum(
            1 for c in results for s in c.skill_breakdown if s.status != "missing"
        )
        unverified_quotes = sum(c.unverified_quote_count for c in results)
        dealbreakers_triggered = sum(len(c.triggered_dealbreakers) for c in results)

        record_trace(
            action="evaluate_batch",
            duration_ms=duration_ms,
            meta={
                "role_title": rubric.role_title,
                "batch_size": len(results),
                "blind_mode": blind_mode,
                "total_quotes_checked": total_quotes,
                "unverified_quotes": unverified_quotes,
                "dealbreakers_triggered": dealbreakers_triggered,
                "candidates": [
                    {
                        "name": c.candidate_name,
                        "score": c.overall_score,
                        "verdict": c.verdict,
                        "unverified_quotes": c.unverified_quote_count,
                        "dealbreakers": len(c.triggered_dealbreakers),
                    }
                    for c in results
                ],
            },
        )
        return results
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Screening failed: {e}")