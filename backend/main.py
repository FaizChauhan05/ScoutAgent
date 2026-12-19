import json
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from backend.agent import build_role_package, evaluate_batch
from backend.parser import extract_text_from_bytes
from backend.schema import CandidateEvaluation, RolePackage, RoleRubric, RubricWeights

app = FastAPI(title="ScoutAgent API", version="1.0.0")

# Allow local Next.js / Vite dev servers and deployed frontends
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RolePackageRequest(BaseModel):
    jd_text: str


@app.get("/api/health")
def health_check():
    return {"status": "ok"}


@app.post("/api/role-package", response_model=RolePackage)
def api_role_package(payload: RolePackageRequest):
    if not payload.jd_text.strip():
        raise HTTPException(status_code=400, detail="jd_text cannot be empty")
    try:
        return build_role_package(payload.jd_text)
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

    try:
        return evaluate_batch(resumes, rubric, blind_mode=blind_mode, weights=weights)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Screening failed: {e}")