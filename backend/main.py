import os
import re
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from backend.agent import APPROVED_PORTALS, build_role_package, evaluate_candidate
from backend.db import (
    create_application,
    create_project,
    create_role,
    deduplicate_db,
    delete_evaluation,
    delete_project,
    delete_role,
    get_evaluation,
    get_project,
    get_role,
    init_db,
    link_role_to_project,
    list_all_evaluations,
    list_candidates_for_role,
    list_projects_with_roles,
    list_roles,
    save_evaluation_result,
    schedule_interview,
    set_application_status,
    update_evaluation_stage,
    update_project,
    update_role_posted_portals,
)
from backend.parser import extract_text_from_bytes
from backend.schema import RoleRubric, RubricWeights

app = FastAPI(title="ScoutAgent API", version="3.0.0")
init_db()

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

AGENT_TRACES = deque(maxlen=50)

VALID_RECRUITER_STAGES = {"New", "Shortlisted", "Interview Scheduled", "Rejected"}
VALID_PROJECT_STATUSES = {"Hiring", "Paused", "Staffed", "Archived"}
PORTAL_CHOICES = APPROVED_PORTALS + ["Direct Upload"]
_PORTAL_CANONICAL = {p.lower(): p for p in PORTAL_CHOICES}
_APPROVED_CANONICAL = {p.lower(): p for p in APPROVED_PORTALS}

_STOPWORDS = {
    "and", "or", "the", "with", "for", "of", "in", "to", "a", "an",
    "years", "yrs", "yr", "plus", "more", "than", "experience", "strong",
}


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
    project_id: int | None = None


class StageUpdateRequest(BaseModel):
    stage: str
    note: str | None = None


class PostedPortalsRequest(BaseModel):
    portals: list[str]
    portal_urls: dict[str, str] | None = None


class ProjectCreateRequest(BaseModel):
    name: str
    description: str = ""
    status: str = "Hiring"
    target_date: str = ""


class ProjectUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    status: str | None = None
    target_date: str | None = None


class RoleProjectLinkRequest(BaseModel):
    project_id: int | None = None


class ScheduleInterviewRequest(BaseModel):
    interview_at: str
    duration_min: int = 45
    meeting_link: str = ""
    notes: str = ""


def _parse_interview_window(interview_at: str, duration_min: int) -> tuple[datetime, datetime]:
    raw = (interview_at or "").strip()
    if not raw:
        raise ValueError("Interview date and time is required")
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    end_dt = dt + timedelta(minutes=max(15, min(240, int(duration_min or 45))))
    return dt, end_dt


def _ics_escape(value: str) -> str:
    return (
        (value or "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _format_human_datetime(dt: datetime) -> str:
    return dt.strftime("%a, %d %b %Y at %I:%M %p").replace(" 0", " ")


def _build_interview_links(ev: dict, role_title: str) -> dict:
    interview_at = (ev.get("interview_at") or "").strip()
    if not interview_at:
        return {
            "google_calendar_url": "",
            "gmail_compose_url": "",
            "ics_download_url": "",
        }
    duration = int(ev.get("interview_duration_min") or 45)
    start_dt, end_dt = _parse_interview_window(interview_at, duration)
    fmt = "%Y%m%dT%H%M%SZ" if start_dt.tzinfo else "%Y%m%dT%H%M%S"
    start_str = start_dt.astimezone(timezone.utc).strftime(fmt) if start_dt.tzinfo else start_dt.strftime(fmt)
    end_str = end_dt.astimezone(timezone.utc).strftime(fmt) if start_dt.tzinfo else end_dt.strftime(fmt)

    candidate_name = ev.get("candidate_name") or ev.get("filename") or "Candidate"
    candidate_email = (ev.get("candidate_email") or "").strip()
    meeting_link = (ev.get("interview_link") or "").strip()
    notes = (ev.get("interview_notes") or "").strip()

    summary = f"Interview: {candidate_name} — {role_title}"
    details_lines = [
        f"Interview for {role_title} ({duration} minutes).",
        f"Candidate: {candidate_name}" + (f" ({candidate_email})" if candidate_email else ""),
    ]
    if meeting_link:
        details_lines.append(f"Meeting Link / Location: {meeting_link}")
    if notes:
        details_lines.append(f"Notes: {notes}")
    details = "\n".join(details_lines)

    cal_params = {
        "action": "TEMPLATE",
        "text": summary,
        "dates": f"{start_str}/{end_str}",
        "details": details,
    }
    if meeting_link:
        cal_params["location"] = meeting_link
    if candidate_email:
        cal_params["add"] = candidate_email

    email_subject = f"Interview Invitation: {role_title}"
    email_lines = [
        f"Hi {candidate_name},",
        "",
        f"We are pleased to invite you to an interview for the {role_title} role.",
        "",
        f"When: {_format_human_datetime(start_dt)}",
        f"Duration: {duration} minutes",
    ]
    if meeting_link:
        email_lines.append(f"Location / Link: {meeting_link}")
    if notes:
        email_lines.append(f"Notes: {notes}")
    email_lines.extend([
        "",
        "Please reply to confirm this time works for you.",
        "",
        "Best regards,",
        "Hiring Team",
    ])
    gmail_params = {
        "view": "cm",
        "fs": "1",
        "to": candidate_email,
        "su": email_subject,
        "body": "\n".join(email_lines),
    }

    return {
        "google_calendar_url": "https://calendar.google.com/calendar/render?" + urlencode(cal_params),
        "gmail_compose_url": "https://mail.google.com/mail/?" + urlencode(gmail_params),
        "ics_download_url": f"/api/evaluations/{ev['id']}/interview.ics",
    }


def _normalize_portal(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return "Direct Upload"
    return _PORTAL_CANONICAL.get(raw.lower(), "Direct Upload")


def _extract_skill_terms(skill: str) -> list[str]:
    """Extract matchable phrases/tokens from compound skill labels."""
    norm = re.sub(r"[()]+", " ", skill.lower())
    segments = [s.strip() for s in re.split(r"[/&,]+", norm) if s.strip()]
    terms = []
    for seg in segments:
        words = [w for w in re.findall(r"[a-z0-9+#.]+", seg) if w not in _STOPWORDS and len(w) >= 2]
        if words:
            terms.append(" ".join(words))
            for w in words:
                if len(w) >= 3 or w in {"ai", "ml", "go", "ci", "qa"}:
                    terms.append(w)
    return list(dict.fromkeys(terms))


def _skill_matches_text(skill: str, norm_text: str) -> bool:
    if not norm_text:
        return False
    clean_skill = re.sub(r"\s+", " ", skill.lower()).strip()
    if clean_skill and clean_skill in norm_text:
        return True
    norm = re.sub(r"[()]+", " ", skill.lower())
    segments = [s.strip() for s in re.split(r"[/&,]+", norm) if s.strip()]
    for seg in segments:
        words = [w for w in re.findall(r"[a-z0-9+#.]+", seg) if w not in _STOPWORDS and len(w) >= 2]
        if not words:
            continue
        # Match full segment phrase or strong token hits
        phrase = " ".join(words)
        if len(phrase) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])", norm_text):
            return True
        if len(words) == 1:
            token = words[0]
            if re.search(r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])", norm_text):
                return True
        else:
            hits = sum(
                1 for w in words
                if re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", norm_text)
            )
            if hits >= max(1, (len(words) + 1) // 2) and (hits >= 2 or len(words) == 2 and hits == 1 and len(words[0]) >= 5):
                # Require at least 2 hits for 3+ word segments, or strong keyword match for 2-word segments
                if len(words) >= 3 and hits >= 2:
                    return True
                if len(words) == 2 and hits == 2:
                    return True
    return False


def _candidate_search_text(ev: dict) -> str:
    resume_text = (ev.get("resume_text") or "").strip()
    if resume_text:
        return re.sub(r"\s+", " ", resume_text).lower()
    parts = [ev.get("one_line_summary") or ""]
    parts.extend(ev.get("past_experience_summary") or [])
    for s in ev.get("skill_breakdown") or []:
        if s.get("status") in ("matched", "partial"):
            parts.append(s.get("skill") or "")
            if s.get("evidence_quote"):
                parts.append(s["evidence_quote"])
    return re.sub(r"\s+", " ", " ".join(parts)).lower()


def _compute_cross_role_matches(ev: dict, all_roles: list[dict]) -> list[dict]:
    norm_text = _candidate_search_text(ev)
    source_role_id = ev.get("role_id")
    matches = []
    for role in all_roles:
        if role["id"] == source_role_id:
            continue
        rubric = role.get("rubric") or {}
        must_skills = list(rubric.get("must_have_skills") or [])
        nice_skills = list(rubric.get("nice_to_have_skills") or [])
        all_skills = must_skills + nice_skills
        if not all_skills:
            continue

        must_matched = [s for s in must_skills if _skill_matches_text(s, norm_text)]
        nice_matched = [s for s in nice_skills if _skill_matches_text(s, norm_text)]
        matched = must_matched + nice_matched
        missing = [s for s in all_skills if s not in matched]

        if must_skills and nice_skills:
            overlap = (len(must_matched) / len(must_skills) * 0.70 + len(nice_matched) / len(nice_skills) * 0.30) * 100
        else:
            overlap = (len(matched) / len(all_skills)) * 100

        matches.append({
            "role_id": role["id"],
            "role_title": role["role_title"],
            "experience_level": rubric.get("experience_level", ""),
            "overlap_pct": round(overlap),
            "matched_skills": matched,
            "missing_skills": missing,
        })

    matches.sort(key=lambda m: (m["overlap_pct"], len(m["matched_skills"])), reverse=True)
    return matches


def _compute_metrics(evals: list[dict]) -> dict:
    total_applied = len(evals)
    completed_list = [e for e in evals if e.get("status") == "completed"]
    processing = sum(1 for e in evals if e.get("status") == "processing")
    queued = sum(1 for e in evals if e.get("status") == "queued")
    failed = sum(1 for e in evals if e.get("status") == "failed")
    completed = len(completed_list)

    stage_counts = {stage: 0 for stage in ["New", "Shortlisted", "Interview Scheduled", "Rejected"]}
    for e in evals:
        st = e.get("recruiter_stage") or "New"
        if st in stage_counts:
            stage_counts[st] += 1
        else:
            stage_counts["New"] += 1

    verdict_counts = {v: 0 for v in ["Strong Interview", "Human Review", "Low Fit"]}
    for e in completed_list:
        v = e.get("verdict")
        if v in verdict_counts:
            verdict_counts[v] += 1

    scores = [int(e.get("overall_score") or 0) for e in completed_list]
    avg_score = round(sum(scores) / len(scores)) if scores else 0
    top_score = max(scores) if scores else 0

    total_unverified_quotes = sum(int(e.get("unverified_quote_count") or 0) for e in completed_list)
    total_dealbreakers_triggered = sum(len(e.get("triggered_dealbreakers") or []) for e in completed_list)
    action_needed = sum(
        1 for e in completed_list
        if e.get("verdict") == "Strong Interview" and (e.get("recruiter_stage") or "New") == "New"
    )

    missing_counter: Counter[str] = Counter()
    for e in completed_list:
        for s in e.get("skill_breakdown") or []:
            tier = (s.get("tier") or "").replace("-", "_")
            if tier == "must_have" and s.get("status") == "missing":
                skill_name = (s.get("skill") or "").strip()
                if skill_name:
                    missing_counter[skill_name] += 1

    top_missing_skills = []
    for skill, count in missing_counter.most_common(3):
        pct = round((count / completed) * 100) if completed else 0
        top_missing_skills.append({"skill": skill, "count": count, "pct": pct})

    return {
        "total_applied": total_applied,
        "completed": completed,
        "processing": processing,
        "queued": queued,
        "failed": failed,
        "stage_counts": stage_counts,
        "verdict_counts": verdict_counts,
        "avg_score": avg_score,
        "top_score": top_score,
        "total_unverified_quotes": total_unverified_quotes,
        "total_dealbreakers_triggered": total_dealbreakers_triggered,
        "action_needed": action_needed,
        "top_missing_skills": top_missing_skills,
    }


def _aggregate_portal_rows(evals: list[dict]) -> list[dict]:
    total = len(evals)
    buckets: dict[str, list[dict]] = {p: [] for p in PORTAL_CHOICES}
    for e in evals:
        portal = _normalize_portal(e.get("source_portal"))
        buckets[portal].append(e)

    rows = []
    for portal in PORTAL_CHOICES:
        items = buckets[portal]
        completed = [i for i in items if i.get("status") == "completed"]
        scores = [int(i.get("overall_score") or 0) for i in completed]
        strong = sum(1 for i in completed if i.get("verdict") == "Strong Interview")
        rows.append({
            "portal": portal,
            "total_applications": len(items),
            "strong_interviews": strong,
            "avg_score": round(sum(scores) / len(scores)) if scores else 0,
            "share_pct": round((len(items) / total) * 100) if total else 0,
        })

    rows.sort(key=lambda r: (r["total_applications"], r["strong_interviews"], r["avg_score"]), reverse=True)
    return rows


# --- Frontend Page Routes ---
@app.get("/")
@app.get("/dashboard")
def serve_dashboard():
    return FileResponse(FRONTEND_DIR / "dashboard" / "index.html")


@app.get("/projects")
def serve_projects():
    return FileResponse(FRONTEND_DIR / "projects" / "index.html")


@app.get("/role-portals")
def serve_role_portals():
    return FileResponse(FRONTEND_DIR / "role_portals" / "index.html")


@app.get("/candidate-screening")
@app.get("/candidate-pipeline")
def serve_candidate_pipeline():
    return FileResponse(FRONTEND_DIR / "candidate_pipeline" / "index.html")


@app.get("/compare")
@app.get("/leaderboard-compare")
def serve_leaderboard_compare():
    return FileResponse(FRONTEND_DIR / "leaderboard_compare" / "index.html")


@app.get("/styles.css")
def serve_shared_styles():
    return FileResponse(FRONTEND_DIR / "styles.css", media_type="text/css")


@app.get("/agent-detail")
def serve_agent_detail():
    return FileResponse(FRONTEND_DIR / "agent_detail" / "index.html")


# --- Health & Telemetry ---
@app.get("/api/health")
def health_check():
    return {"status": "ok", "version": "3.0.0"}


@app.post("/api/admin/deduplicate")
def api_admin_deduplicate():
    return deduplicate_db()


@app.get("/api/agent-telemetry")
def get_agent_telemetry():
    return {
        "api_version": "3.0.0",
        "primary_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "must_have_weight": 0.70,
        "nice_to_have_weight": 0.30,
        "dealbreaker_penalty": 25,
        "max_workers": 4,
        "approved_portals": APPROVED_PORTALS,
        "recent_runs": list(AGENT_TRACES),
    }


# --- Projects CRUD ---
@app.get("/api/projects")
def api_list_projects():
    return list_projects_with_roles()


@app.post("/api/projects", status_code=201)
def api_create_project(payload: ProjectCreateRequest):
    if not payload.name.strip():
        raise HTTPException(status_code=400, detail="Project name cannot be empty")
    status = payload.status.strip() or "Hiring"
    if status not in VALID_PROJECT_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {', '.join(sorted(VALID_PROJECT_STATUSES))}")
    project_id = create_project(
        name=payload.name,
        description=payload.description,
        status=status,
        target_date=payload.target_date,
    )
    return get_project(project_id)


@app.patch("/api/projects/{project_id}")
def api_update_project(project_id: int, payload: ProjectUpdateRequest):
    if payload.status is not None and payload.status.strip() not in VALID_PROJECT_STATUSES:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {', '.join(sorted(VALID_PROJECT_STATUSES))}")
    if not update_project(
        project_id,
        name=payload.name,
        description=payload.description,
        status=payload.status,
        target_date=payload.target_date,
    ):
        raise HTTPException(status_code=404, detail="Project not found")
    return get_project(project_id)


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: int):
    if not delete_project(project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    return {"deleted": True, "project_id": project_id}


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


@app.patch("/api/roles/{role_id}/project")
def api_link_role_project(role_id: int, payload: RoleProjectLinkRequest):
    if not get_role(role_id):
        raise HTTPException(status_code=404, detail="Role not found")
    if payload.project_id is not None and not get_project(payload.project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    link_role_to_project(role_id, payload.project_id)
    return {"role_id": role_id, "project_id": payload.project_id}


@app.patch("/api/roles/{role_id}/posted-portals")
def api_update_role_posted_portals(role_id: int, payload: PostedPortalsRequest):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    cleaned_portals: list[str] = []
    seen = set()
    for p in payload.portals:
        canonical = _APPROVED_CANONICAL.get((p or "").strip().lower())
        if not canonical:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid portal '{p}'. Allowed portals: {', '.join(APPROVED_PORTALS)}",
            )
        if canonical not in seen:
            cleaned_portals.append(canonical)
            seen.add(canonical)

    cleaned_urls = None
    if payload.portal_urls is not None:
        cleaned_urls = {}
        for k, v in payload.portal_urls.items():
            canonical = _APPROVED_CANONICAL.get((k or "").strip().lower())
            if canonical and (v or "").strip():
                cleaned_urls[canonical] = v.strip()

    update_role_posted_portals(role_id, cleaned_portals, cleaned_urls)
    return {
        "role_id": role_id,
        "posted_portals": cleaned_portals,
        "portal_urls": cleaned_urls if cleaned_urls is not None else role.get("portal_urls", {}),
    }


@app.post("/api/role-package")
def api_role_package(payload: RolePackageRequest):
    if not payload.jd_text.strip():
        raise HTTPException(status_code=400, detail="jd_text cannot be empty")
    if payload.project_id is not None and not get_project(payload.project_id):
        raise HTTPException(status_code=404, detail="Project not found")
    t0 = time.perf_counter()
    try:
        result = build_role_package(payload.jd_text)
        data = result.model_dump()
        role_id = create_role(payload.jd_text, data, project_id=payload.project_id)
        data["id"] = role_id
        data["project_id"] = payload.project_id
        data["posted_portals"] = []
        data["portal_urls"] = {}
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


# --- Analytics Endpoints (Pure SQLite/Python) ---
@app.get("/api/dashboard-metrics")
def api_dashboard_metrics():
    all_evals = list_all_evaluations(include_resume_text=False)
    metrics = _compute_metrics(all_evals)
    metrics["role_id"] = None
    metrics["role_title"] = "All Roles"
    return metrics


@app.get("/api/roles/{role_id}/metrics")
def api_role_metrics(role_id: int):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    evals = list_candidates_for_role(role_id, include_resume_text=False)
    metrics = _compute_metrics(evals)
    metrics["role_id"] = role_id
    metrics["role_title"] = role["role_title"]
    return metrics


@app.get("/api/portal-analytics")
def api_portal_analytics(role_id: int | None = Query(default=None)):
    roles = list_roles()
    all_evals = list_all_evaluations(include_resume_text=False)

    if role_id is not None:
        if not any(r["id"] == role_id for r in roles):
            raise HTTPException(status_code=404, detail="Role not found")
        scoped_evals = [e for e in all_evals if e["role_id"] == role_id]
    else:
        scoped_evals = all_evals

    overall_portals = _aggregate_portal_rows(scoped_evals)
    top_portal = overall_portals[0]["portal"] if overall_portals and overall_portals[0]["total_applications"] > 0 else "—"

    evals_by_role: dict[int, list[dict]] = {}
    for e in all_evals:
        evals_by_role.setdefault(e["role_id"], []).append(e)

    by_role = []
    for role in roles:
        r_evals = evals_by_role.get(role["id"], [])
        breakdown = _aggregate_portal_rows(r_evals)
        r_top = breakdown[0]["portal"] if breakdown and breakdown[0]["total_applications"] > 0 else "—"
        by_role.append({
            "role_id": role["id"],
            "role_title": role["role_title"],
            "experience_level": (role.get("rubric") or {}).get("experience_level", ""),
            "posted_portals": role.get("posted_portals", []),
            "total_applied": len(r_evals),
            "screened_count": sum(1 for e in r_evals if e.get("status") == "completed"),
            "strong_interviews": sum(
                1 for e in r_evals if e.get("status") == "completed" and e.get("verdict") == "Strong Interview"
            ),
            "top_portal": r_top,
            "portal_breakdown": breakdown,
        })

    return {
        "overall_portals": overall_portals,
        "top_portal": top_portal,
        "by_role": by_role,
    }


# --- Event-Driven Screening Worker ---
def _process_single_application(
    eval_id: int,
    role_title: str,
    filename: str,
    resume_text: str,
    rubric: RoleRubric,
    weights: RubricWeights,
):
    set_application_status(eval_id, "processing")
    t0 = time.perf_counter()
    try:
        evaluation = evaluate_candidate(
            resume_text=resume_text,
            rubric=rubric,
            filename=filename,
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
    source_portal: str = Form("Direct Upload"),
    must_have_weight: float = Form(0.70),
    nice_to_have_weight: float = Form(0.30),
    dealbreaker_penalty: int = Form(25),
):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")

    portal = _normalize_portal(source_portal)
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
        eval_id = create_application(role_id, filename, source_portal=portal, resume_text=text)
        queued_ids.append(eval_id)
        background_tasks.add_task(
            _process_single_application,
            eval_id,
            role["role_title"],
            filename,
            text,
            rubric,
            weights,
        )

    if not queued_ids:
        raise HTTPException(status_code=400, detail="No readable resume text found in uploaded files")

    return {
        "role_id": role_id,
        "source_portal": portal,
        "queued_count": len(queued_ids),
        "application_ids": queued_ids,
    }


@app.get("/api/roles/{role_id}/candidates")
def api_list_role_candidates(role_id: int):
    role = get_role(role_id)
    if not role:
        raise HTTPException(status_code=404, detail="Role not found")
    all_roles = list_roles()
    candidates = list_candidates_for_role(role_id, include_resume_text=True)
    for c in candidates:
        if c.get("status") == "completed":
            matches = _compute_cross_role_matches(c, all_roles)
            c["top_cross_role_match"] = matches[0] if matches else None
        else:
            c["top_cross_role_match"] = None
        if c.get("interview_at"):
            try:
                c.update(_build_interview_links(c, role["role_title"]))
            except Exception:
                pass
        c["has_resume_text"] = bool((c.get("resume_text") or "").strip())
        c.pop("resume_text", None)
    return candidates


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


# --- Interview Scheduling & Calendar Integration ---
@app.post("/api/evaluations/{eval_id}/schedule-interview")
def api_schedule_interview(eval_id: int, payload: ScheduleInterviewRequest):
    ev = get_evaluation(eval_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    role = get_role(ev["role_id"])
    role_title = role["role_title"] if role else "Open Role"

    try:
        _parse_interview_window(payload.interview_at, payload.duration_min)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid interview_at datetime format")

    duration = max(15, min(240, int(payload.duration_min or 45)))
    schedule_interview(
        eval_id=eval_id,
        interview_at=payload.interview_at,
        duration_min=duration,
        meeting_link=payload.meeting_link,
        notes=payload.notes,
    )
    updated = get_evaluation(eval_id)
    updated.pop("resume_text", None)
    links = _build_interview_links(updated, role_title)
    updated.update(links)
    return updated


@app.get("/api/evaluations/{eval_id}/interview.ics")
def api_download_interview_ics(eval_id: int):
    ev = get_evaluation(eval_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    interview_at = (ev.get("interview_at") or "").strip()
    if not interview_at:
        raise HTTPException(status_code=400, detail="No interview scheduled for this candidate")

    role = get_role(ev["role_id"])
    role_title = role["role_title"] if role else "Open Role"
    duration = int(ev.get("interview_duration_min") or 45)
    start_dt, end_dt = _parse_interview_window(interview_at, duration)
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fmt = "%Y%m%dT%H%M%SZ" if start_dt.tzinfo else "%Y%m%dT%H%M%S"
    dtstart = start_dt.astimezone(timezone.utc).strftime(fmt) if start_dt.tzinfo else start_dt.strftime(fmt)
    dtend = end_dt.astimezone(timezone.utc).strftime(fmt) if start_dt.tzinfo else end_dt.strftime(fmt)

    candidate_name = ev.get("candidate_name") or ev.get("filename") or "Candidate"
    candidate_email = (ev.get("candidate_email") or "").strip()
    location = (ev.get("interview_link") or "").strip()
    notes = (ev.get("interview_notes") or "").strip()
    summary = f"Interview: {candidate_name} — {role_title}"
    desc = f"Interview for {role_title} ({duration} minutes)."
    if location:
        desc += f"\nLocation / Link: {location}"
    if notes:
        desc += f"\nNotes: {notes}"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//ScoutAgent//Interview Scheduler//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:scoutagent-eval-{eval_id}@scoutagent.local",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART:{dtstart}",
        f"DTEND:{dtend}",
        f"SUMMARY:{_ics_escape(summary)}",
        f"DESCRIPTION:{_ics_escape(desc)}",
        f"LOCATION:{_ics_escape(location)}",
        "ORGANIZER;CN=ScoutAgent Hiring Team:mailto:hiring@scoutagent.local",
    ]
    if candidate_email:
        lines.append(f"ATTENDEE;CN={_ics_escape(candidate_name)};RSVP=TRUE:mailto:{candidate_email}")
    lines.extend([
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])
    slug = re.sub(r"[^a-z0-9]+", "_", candidate_name.lower()).strip("_") or f"eval_{eval_id}"
    return Response(
        content="\r\n".join(lines),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="interview_{slug}.ics"'},
    )


# --- Cross-Role Matching & Zero-Reupload Re-Screening ---
@app.get("/api/evaluations/{eval_id}/cross-role-matches")
def api_cross_role_matches(eval_id: int):
    ev = get_evaluation(eval_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    all_roles = list_roles()
    return _compute_cross_role_matches(ev, all_roles)


@app.post("/api/evaluations/{eval_id}/rescreen-for-role/{target_role_id}", status_code=202)
def api_rescreen_for_role(
    eval_id: int,
    target_role_id: int,
    background_tasks: BackgroundTasks,
):
    ev = get_evaluation(eval_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Evaluation not found")
    target_role = get_role(target_role_id)
    if not target_role:
        raise HTTPException(status_code=404, detail="Target role not found")

    resume_text = (ev.get("resume_text") or "").strip()
    if not resume_text:
        raise HTTPException(
            status_code=400,
            detail="No saved resume text available for this candidate to re-screen",
        )

    rubric = RoleRubric.model_validate(target_role["rubric"])
    weights = RubricWeights()
    filename = ev.get("filename") or "resume.txt"
    source_portal = ev.get("source_portal") or "Direct Upload"

    new_eval_id = create_application(
        role_id=target_role_id,
        filename=filename,
        source_portal=source_portal,
        resume_text=resume_text,
    )
    background_tasks.add_task(
        _process_single_application,
        new_eval_id,
        target_role["role_title"],
        filename,
        resume_text,
        rubric,
        weights,
    )
    return {
        "application_id": new_eval_id,
        "source_eval_id": eval_id,
        "target_role_id": target_role_id,
        "target_role_title": target_role["role_title"],
        "source_portal": source_portal,
    }


# --- Rich Demo Seeding (Projects + Roles + Cross-Role Candidates) ---
@app.post("/api/seed-demo")
def api_seed_demo():
    existing_projects = {p["name"]: p["id"] for p in list_projects_with_roles()}
    existing_roles = {r["role_title"]: r for r in list_roles()}

    projects_created = 0
    # 1. Two sample projects (skip if already present)
    if "ScoutAgent Core v2" in existing_projects:
        core_proj_id = existing_projects["ScoutAgent Core v2"]
    else:
        core_proj_id = create_project(
            name="ScoutAgent Core v2",
            description="Deterministic citation verification and batch LLM resume scoring pipeline.",
            status="Hiring",
            target_date="Q1 2027",
        )
        projects_created += 1

    if "Recruiter Analytics Platform" in existing_projects:
        analytics_proj_id = existing_projects["Recruiter Analytics Platform"]
    else:
        analytics_proj_id = create_project(
            name="Recruiter Analytics Platform",
            description="India portal attribution, hiring funnel metrics, and cross-role talent matching.",
            status="Hiring",
            target_date="Q2 2027",
        )
        projects_created += 1

    # 2. Role A: Junior AI Engineer
    junior_ai_jd = (
        "We are hiring a Junior AI Engineer (0-2 years) in India to build reliable LLM-powered backend "
        "workflows in Python and FastAPI. Must-have skills: Python, FastAPI, LLM APIs / Prompt "
        "Engineering, SQL, and Git & Testing. Nice-to-have: RAG / Vector Databases and Docker. "
        "Dealbreaker: No hands-on Python project or production code."
    )
    junior_ai_pkg = {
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
            "Junior AI Engineer (0-2 yrs) | Bengaluru / Hybrid\n"
            "Stack: Python, FastAPI, SQL, LLM APIs, Git/pytest\n"
            "Bonus: RAG/vector databases, Docker\n"
            "Requirement: At least one hands-on Python project with working code."
        ),
        "recommended_platforms": [
            {
                "platform": "Naukri.com",
                "reason": "Largest India engineering talent pool for fast, high-volume Python & FastAPI sourcing.",
            },
            {
                "platform": "Hirist",
                "reason": "Tech-only Indian portal with strong pre-filtered backend and applied AI profiles.",
            },
            {
                "platform": "Wellfound",
                "reason": "Strong pool of early-career startup builders experienced with LLM APIs and FastAPI.",
            },
        ],
    }
    if "Junior AI Engineer" in existing_roles:
        junior_role_id = existing_roles["Junior AI Engineer"]["id"]
    else:
        junior_role_id = create_role(
            junior_ai_jd,
            junior_ai_pkg,
            project_id=core_proj_id,
            posted_portals=["Naukri.com", "Hirist", "Wellfound"],
            portal_urls={
                "Naukri.com": "https://www.naukri.com/job-listings-junior-ai-engineer",
                "Hirist": "https://www.hirist.tech/j/junior-ai-engineer-python",
                "Wellfound": "https://wellfound.com/jobs/junior-ai-engineer",
            },
        )

    # 3. Role B: Engineering Manager
    em_jd = (
        "We are hiring an Engineering Manager (8+ years) to lead our 15+ person AI Platform and "
        "Recruiter Analytics org in India. Must-have skills: Org Scaling (15+ eng), Hiring & Coaching, "
        "Cross-Functional Delivery & OKRs, and AI Roadmap & Eval Governance. "
        "Nice-to-have: Python / System Architecture and Hiring Process Metrics. "
        "Dealbreaker: Less than 2 years of direct engineering people management."
    )
    em_pkg = {
        "rubric": {
            "role_title": "Engineering Manager",
            "must_have_skills": [
                "Org Scaling (15+ eng)",
                "Hiring & Coaching",
                "Cross-Functional Delivery & OKRs",
                "AI Roadmap & Eval Governance",
            ],
            "nice_to_have_skills": [
                "Python / System Architecture",
                "Hiring Process Metrics",
            ],
            "dealbreakers": [
                "Less than 2 years of direct engineering people management",
            ],
            "experience_level": "Manager / Lead (8+ yrs)",
        },
        "linkedin_post": (
            "We're looking for an Engineering Manager to lead our AI Platform & Recruiter Analytics teams.\n\n"
            "You'll scale a 15+ engineer org, mentor senior ICs, partner with Product on quarterly OKRs, "
            "and champion deterministic AI evaluation governance.\n\n"
            "If you thrive at the intersection of people leadership and rigorous engineering, let's connect!"
        ),
        "concise_job_board_post": (
            "Engineering Manager (8+ yrs) | Bengaluru / Hybrid\n"
            "Scope: Scale 15+ engineers, Hiring & Coaching, OKRs, AI Eval Governance\n"
            "Bonus: Python/System Architecture, Hiring Process Metrics\n"
            "Requirement: 2+ years of direct engineering people management."
        ),
        "recommended_platforms": [
            {
                "platform": "LinkedIn Jobs",
                "reason": "Highest reach for experienced engineering managers and passive leadership talent.",
            },
            {
                "platform": "Foundit",
                "reason": "Strong enterprise leadership coverage across Bengaluru, Hyderabad, and NCR.",
            },
            {
                "platform": "Indeed India",
                "reason": "Supplemental reach for established managers across metro and hybrid hubs.",
            },
        ],
    }
    if "Engineering Manager" in existing_roles:
        em_role_id = existing_roles["Engineering Manager"]["id"]
    else:
        em_role_id = create_role(
            em_jd,
            em_pkg,
            project_id=analytics_proj_id,
            posted_portals=["LinkedIn Jobs", "Foundit", "Indeed India"],
            portal_urls={
                "LinkedIn Jobs": "https://www.linkedin.com/jobs/view/engineering-manager-ai",
                "Foundit": "https://www.foundit.in/job/engineering-manager-ai-platform",
                "Indeed India": "https://in.indeed.com/viewjob?jk=eng-manager-demo",
            },
        )

    junior_candidates = [
        (
            "priya_nair_resume.pdf",
            "Naukri.com",
            "Shortlisted",
            "Top candidate; schedule technical round.",
            (
                "Priya Nair | priya.nair@example.com | Bengaluru\n"
                "AI Engineering Intern at Northstar Docs (2025)\n"
                "Built a FastAPI document Q&A service in Python 3.12 processing 1,500+ PDFs weekly.\n"
                "Designed REST endpoints and background workers with FastAPI and Pydantic v2 validation.\n"
                "Implemented structured JSON prompting with retry fallbacks, cutting malformed outputs by 82%.\n"
                "Wrote indexed PostgreSQL queries to store prompt traces, latency, and feedback labels.\n"
                "Maintained pytest unit tests for parsing helpers and PR workflows on GitHub.\n"
                "Shipped hybrid pgvector + keyword search improving top-5 recall from 0.64 to 0.89.\n"
                "Containerized API and worker services using multi-stage Dockerfiles for staging deploys."
            ),
            {
                "candidate_name": "Priya Nair",
                "candidate_email": "priya.nair@example.com",
                "overall_score": 93,
                "verdict": "Strong Interview",
                "one_line_summary": "Built and deployed a FastAPI RAG assistant in Python with pytest coverage, SQL logging, and Dockerized CI.",
                "past_experience_summary": [
                    "AI Engineering Intern at Northstar Docs (2025): Built a FastAPI document Q&A service using structured outputs and PostgreSQL.",
                    "Undergraduate Research Assistant (2024): Implemented hybrid BM25 + pgvector retrieval evaluated against 200 golden queries.",
                    "Open-source contributor: Added pytest unit tests and GitHub Actions linting for a Python PDF extraction CLI.",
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
                "key_gaps": ["Limited end-to-end load testing and mock-based LLM integration tests."],
                "interview_questions": [
                    "Walk through how you measured the 0.64 to 0.89 recall improvement on your hybrid pgvector pipeline.",
                    "When you reduced malformed LLM outputs by 82%, what failure modes persisted and how did fallbacks handle them?",
                    "How would you structure pytest integration tests for FastAPI endpoints that call an external LLM API?",
                ],
                "outreach_email": (
                    "Hi Priya,\n\n"
                    "We reviewed your application for the Junior AI Engineer role and were impressed by "
                    "your FastAPI document Q&A work and pgvector evaluation pipeline at Northstar Docs.\n\n"
                    "Would you be open to a 45-minute technical interview this week?\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Priya,\n\n"
                    "Thank you for applying to the Junior AI Engineer role. We appreciate you sharing your work "
                    "and will keep your profile in mind for future openings.\n\n"
                    "Best wishes,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "rohan_kulkarni_resume.pdf",
            "Hirist",
            "New",
            "",
            (
                "Rohan Kulkarni | rohan.kulkarni@example.com | Pune\n"
                "Engineering Manager, Platform at FinStack India (2021-2026)\n"
                "Led org scaling from 6 to 19 engineers across 3 squads; owned Hiring & Coaching, career ladders, and retention.\n"
                "Drove Cross-Functional Delivery & OKRs with Product and Data Science across quarterly roadmaps.\n"
                "Established AI Roadmap & Eval Governance frameworks, reviewing prompt quality metrics and release gates.\n"
                "Tracked Hiring Process Metrics (time-to-offer, interview signal rate) reducing ramp time by 28%.\n"
                "Hands-on Python & System Architecture reviews, PostgreSQL SQL optimization, Git CI/CD & pytest standards.\n"
                "Containerized internal tooling with Docker and prototyped a lightweight FastAPI webhook service."
            ),
            {
                "candidate_name": "Rohan Kulkarni",
                "candidate_email": "rohan.kulkarni@example.com",
                "overall_score": 64,
                "verdict": "Human Review",
                "one_line_summary": "Overqualified engineering leader (managed 19 engineers); strong Python/SQL fundamentals but limited hands-on LLM API coding.",
                "past_experience_summary": [
                    "Engineering Manager at FinStack India (2021-2026): Scaled org from 6 to 19 engineers, owning hiring, coaching, and AI eval governance.",
                    "Tech Lead at FinStack India (2018-2021): Owned Python backend system architecture, PostgreSQL tuning, and Dockerized CI/CD.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Python",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Hands-on Python & System Architecture reviews, PostgreSQL SQL optimization, Git CI/CD & pytest standards.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "FastAPI",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "prototyped a lightweight FastAPI webhook service.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "LLM APIs / Prompt Engineering",
                        "tier": "must_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "SQL",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "PostgreSQL SQL optimization, Git CI/CD & pytest standards.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Git & Testing",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Git CI/CD & pytest standards.",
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
                        "evidence_quote": "Containerized internal tooling with Docker",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": ["Likely over-leveled for Junior AI Engineer; strong match for Engineering Manager opening."],
                "key_gaps": ["Direct LLM API integration", "RAG / vector database experience"],
                "interview_questions": [
                    "You led a 19-person engineering org—what drew you to apply for a Junior AI Engineer IC role?",
                    "Walk through the AI Roadmap & Eval Governance framework you rolled out at FinStack India.",
                    "Would you be open to being considered for our open Engineering Manager position instead?",
                ],
                "outreach_email": (
                    "Hi Rohan,\n\n"
                    "Thank you for applying! Your leadership scaling a 19-engineer team and driving AI eval governance "
                    "at FinStack India stood out immediately. We actually have an open Engineering Manager role that "
                    "looks like a much stronger match—would you be open to a quick chat?\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Rohan,\n\n"
                    "Thank you for applying to the Junior AI Engineer role. We think your background is much more senior "
                    "than this IC role requires, and we'd love to keep you in mind for leadership openings.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "devon_brooks_resume.pdf",
            "Wellfound",
            "New",
            "",
            (
                "Devon Brooks | devon.brooks@example.com | Hyderabad\n"
                "Skills: Python, FastAPI, Flask, LangChain, RAG, LLMs, Prompt Engineering.\n"
                "Junior Data Analyst at Harbor Logistics (2024-2025)\n"
                "Automated weekly CSV ingestion and reporting using Python and pandas.\n"
                "Authored recurring PostgreSQL reporting queries across 4 operations tables.\n"
                "Used Git for version control across team capstone repository.\n"
                "Packaged capstone Flask app and database with Docker Compose for local demos."
            ),
            {
                "candidate_name": "Devon Brooks",
                "candidate_email": "devon.brooks@example.com",
                "overall_score": 57,
                "verdict": "Human Review",
                "one_line_summary": "Solid Python/SQL scripting and Docker basics, but lists LLM/RAG buzzwords without concrete project evidence.",
                "past_experience_summary": [
                    "Junior Data Analyst at Harbor Logistics (2024-2025): Built weekly SQL reports and Python pandas cleanup scripts.",
                    "Bootcamp Capstone (2024): Created a Flask tracker app with SQLite and basic Docker Compose setup.",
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
                    "Your resume lists FastAPI, LangChain, and RAG under Skills—can you walk through a repo where you used them?",
                    "How did you validate data quality in your Harbor Logistics Python pipelines?",
                    "Tell us about a real LLM API call you wrote: how did you handle retries or bad responses?",
                ],
                "outreach_email": (
                    "Hi Devon,\n\n"
                    "Thanks for applying to the Junior AI Engineer role. Your SQL and Python automation experience "
                    "stood out, and we'd like to schedule a quick 20-minute screen to discuss your FastAPI and LLM work.\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Devon,\n\n"
                    "Thank you for applying. We're looking for stronger hands-on evidence in FastAPI and production LLM APIs "
                    "right now, and encourage you to reapply as you build more projects.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 1,
            },
        ),
        (
            "jordan_patel_resume.txt",
            "Direct Upload",
            "Rejected",
            "No hands-on Python project.",
            (
                "Jordan Patel | jordan.patel@example.com | Mumbai\n"
                "Marketing Operations Specialist at BrightCart (2023-2025)\n"
                "Wrote SQL queries to export campaign funnel metrics into Looker Studio.\n"
                "Collaborated with web engineers using GitHub issues for tracking releases.\n"
                "Completed introductory ChatGPT prompting workshops for marketing copywriting.\n"
                "Ran prebuilt analytics containers locally with Docker Desktop for reporting."
            ),
            {
                "candidate_name": "Jordan Patel",
                "candidate_email": "jordan.patel@example.com",
                "overall_score": 18,
                "verdict": "Low Fit",
                "one_line_summary": "Background is in marketing analytics and no-code dashboards with no hands-on Python code; dealbreaker triggered.",
                "past_experience_summary": [
                    "Marketing Operations Specialist at BrightCart (2023-2025): Managed CRM workflows, Looker Studio dashboards, and SQL exports.",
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
                    "Have you built any standalone Python scripts or APIs outside of no-code tools?",
                    "How comfortable are you moving from SQL analytics into writing tested backend Python services?",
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
                    "Thank you for applying. This role requires hands-on Python backend engineering and API development "
                    "from day one. We appreciate your time and wish you the best in your next role.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "ananya_iyer_resume.pdf",
            "LinkedIn Jobs",
            "Interview Scheduled",
            "Great FastAPI + LLM API depth; technical round booked.",
            (
                "Ananya Iyer | ananya.iyer@example.com | Bengaluru\n"
                "Software Engineer at PromptLayer Labs (2024-2026)\n"
                "Built production Python services and FastAPI endpoints handling LLM API orchestration.\n"
                "Designed evaluation prompts and retry harnesses with Gemini structured outputs.\n"
                "Optimized SQL schemas and analytics queries in PostgreSQL.\n"
                "Wrote comprehensive pytest suites and managed code reviews via Git.\n"
                "Deployed microservices using Docker containers in CI pipelines."
            ),
            {
                "candidate_name": "Ananya Iyer",
                "candidate_email": "ananya.iyer@example.com",
                "overall_score": 85,
                "verdict": "Strong Interview",
                "one_line_summary": "All 5 must-have skills matched with verified production quotes plus Docker CI experience.",
                "past_experience_summary": [
                    "Software Engineer at PromptLayer Labs (2024-2026): Built Python/FastAPI LLM orchestration APIs and structured prompt harnesses.",
                    "Backend Intern at MetricFlow (2023): Optimized PostgreSQL reporting queries and added pytest CI checks.",
                ],
                "skill_breakdown": [
                    {"skill": "Python", "tier": "must_have", "status": "matched", "evidence_quote": "Built production Python services and FastAPI endpoints handling LLM API orchestration.", "quote_verified": True},
                    {"skill": "FastAPI", "tier": "must_have", "status": "matched", "evidence_quote": "FastAPI endpoints handling LLM API orchestration.", "quote_verified": True},
                    {"skill": "LLM APIs / Prompt Engineering", "tier": "must_have", "status": "matched", "evidence_quote": "Designed evaluation prompts and retry harnesses with Gemini structured outputs.", "quote_verified": True},
                    {"skill": "SQL", "tier": "must_have", "status": "matched", "evidence_quote": "Optimized SQL schemas and analytics queries in PostgreSQL.", "quote_verified": True},
                    {"skill": "Git & Testing", "tier": "must_have", "status": "matched", "evidence_quote": "Wrote comprehensive pytest suites and managed code reviews via Git.", "quote_verified": True},
                    {"skill": "RAG / Vector Databases", "tier": "nice_to_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "Docker", "tier": "nice_to_have", "status": "matched", "evidence_quote": "Deployed microservices using Docker containers in CI pipelines.", "quote_verified": True},
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["RAG / Vector Databases"],
                "interview_questions": [
                    "How did you evaluate structured output accuracy across prompt revisions at PromptLayer Labs?",
                    "Walk through a tricky concurrency or rate-limit issue you solved in FastAPI.",
                    "How would you design chunking and retrieval if adding RAG to your current service?",
                ],
                "outreach_email": "Hi Ananya,\n\nWe loved your Python, FastAPI, and Gemini structured-output experience at PromptLayer Labs. Looking forward to your technical interview!\n\nBest,\nHiring Team",
                "rejection_email": "Hi Ananya,\n\nThank you for applying to the Junior AI Engineer role. We appreciate your time and will stay in touch.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
        (
            "karthik_menon_resume.pdf",
            "Indeed India",
            "New",
            "",
            (
                "Karthik Menon | karthik.menon@example.com | Kochi\n"
                "Junior Backend Developer at CloudMint (2024-2026)\n"
                "Developed REST APIs in Python and FastAPI backed by PostgreSQL SQL tables.\n"
                "Integrated LLM APIs for automated ticket classification and summarization.\n"
                "Used Git branching and basic unit tests for weekly deployments.\n"
                "Built an internal RAG prototype indexing support docs in a vector database."
            ),
            {
                "candidate_name": "Karthik Menon",
                "candidate_email": "karthik.menon@example.com",
                "overall_score": 78,
                "verdict": "Strong Interview",
                "one_line_summary": "Solid Python/FastAPI/LLM builder with an internal RAG prototype; testing depth needs probing.",
                "past_experience_summary": [
                    "Junior Backend Developer at CloudMint (2024-2026): Built FastAPI services, SQL schemas, and LLM ticket triage.",
                ],
                "skill_breakdown": [
                    {"skill": "Python", "tier": "must_have", "status": "matched", "evidence_quote": "Developed REST APIs in Python and FastAPI backed by PostgreSQL SQL tables.", "quote_verified": True},
                    {"skill": "FastAPI", "tier": "must_have", "status": "matched", "evidence_quote": "REST APIs in Python and FastAPI backed by PostgreSQL SQL tables.", "quote_verified": True},
                    {"skill": "LLM APIs / Prompt Engineering", "tier": "must_have", "status": "matched", "evidence_quote": "Integrated LLM APIs for automated ticket classification and summarization.", "quote_verified": True},
                    {"skill": "SQL", "tier": "must_have", "status": "matched", "evidence_quote": "backed by PostgreSQL SQL tables.", "quote_verified": True},
                    {"skill": "Git & Testing", "tier": "must_have", "status": "partial", "evidence_quote": "Used Git branching and basic unit tests for weekly deployments.", "quote_verified": True},
                    {"skill": "RAG / Vector Databases", "tier": "nice_to_have", "status": "matched", "evidence_quote": "Built an internal RAG prototype indexing support docs in a vector database.", "quote_verified": True},
                    {"skill": "Docker", "tier": "nice_to_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["Docker", "Automated integration testing"],
                "interview_questions": [
                    "How did you measure precision/recall on your automated LLM ticket classifier?",
                    "Walk through how your internal RAG prototype handles updated documentation.",
                    "What unit or integration tests do you write before merging FastAPI PRs?",
                ],
                "outreach_email": "Hi Karthik,\n\nYour FastAPI, LLM ticket triage, and RAG prototype at CloudMint stood out. Would you be open to a 30-minute technical screen?\n\nBest,\nHiring Team",
                "rejection_email": "Hi Karthik,\n\nThank you for applying for the Junior AI Engineer role. We appreciate your time and wish you the best.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
        (
            "neha_sharma_resume.pdf",
            "Foundit",
            "New",
            "",
            (
                "Neha Sharma | neha.sharma@example.com | Jaipur\n"
                "Python Developer at InfoWave Systems (2024-2026)\n"
                "Wrote Python ETL scripts and SQL queries for billing reconciliation.\n"
                "Used Git for source control across daily release cycles.\n"
                "Packaged internal CLI tools using Docker containers."
            ),
            {
                "candidate_name": "Neha Sharma",
                "candidate_email": "neha.sharma@example.com",
                "overall_score": 50,
                "verdict": "Human Review",
                "one_line_summary": "Dependable Python/SQL/Docker developer, but no FastAPI or LLM API project experience yet.",
                "past_experience_summary": [
                    "Python Developer at InfoWave Systems (2024-2026): Maintained Python ETL pipelines, SQL billing checks, and Docker CLI tools.",
                ],
                "skill_breakdown": [
                    {"skill": "Python", "tier": "must_have", "status": "matched", "evidence_quote": "Wrote Python ETL scripts and SQL queries for billing reconciliation.", "quote_verified": True},
                    {"skill": "FastAPI", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "LLM APIs / Prompt Engineering", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "SQL", "tier": "must_have", "status": "matched", "evidence_quote": "SQL queries for billing reconciliation.", "quote_verified": True},
                    {"skill": "Git & Testing", "tier": "must_have", "status": "partial", "evidence_quote": "Used Git for source control across daily release cycles.", "quote_verified": True},
                    {"skill": "RAG / Vector Databases", "tier": "nice_to_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "Docker", "tier": "nice_to_have", "status": "matched", "evidence_quote": "Packaged internal CLI tools using Docker containers.", "quote_verified": True},
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["FastAPI", "LLM APIs / Prompt Engineering", "RAG / Vector Databases"],
                "interview_questions": [
                    "Have you built any REST APIs in FastAPI or Flask outside your ETL work?",
                    "Tell us about your interest in transitioning from ETL into LLM backend engineering.",
                    "How do you test data integrity in your billing reconciliation scripts?",
                ],
                "outreach_email": "Hi Neha,\n\nThanks for applying to the Junior AI Engineer role. Your Python, SQL, and Docker background looks solid—let's chat briefly about your API and AI interest.\n\nBest,\nHiring Team",
                "rejection_email": "Hi Neha,\n\nThank you for applying. We're prioritizing hands-on FastAPI and LLM API experience right now, and wish you the best.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
        (
            "arjun_verma_resume.pdf",
            "Naukri.com",
            "Rejected",
            "Missing FastAPI and LLM API depth.",
            (
                "Arjun Verma | arjun.verma@example.com | Ahmedabad\n"
                "QA & Automation Engineer at SoftEdge (2023-2025)\n"
                "Maintained Python scripts for API smoke testing and SQL checks.\n"
                "Used Git repositories and Docker test runners for nightly QA suites."
            ),
            {
                "candidate_name": "Arjun Verma",
                "candidate_email": "arjun.verma@example.com",
                "overall_score": 43,
                "verdict": "Low Fit",
                "one_line_summary": "QA automation background with Python/Docker basics, but lacks backend API and LLM development.",
                "past_experience_summary": [
                    "QA & Automation Engineer at SoftEdge (2023-2025): Built Python smoke tests and Dockerized nightly QA runs.",
                ],
                "skill_breakdown": [
                    {"skill": "Python", "tier": "must_have", "status": "partial", "evidence_quote": "Maintained Python scripts for API smoke testing and SQL checks.", "quote_verified": True},
                    {"skill": "FastAPI", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "LLM APIs / Prompt Engineering", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "SQL", "tier": "must_have", "status": "partial", "evidence_quote": "API smoke testing and SQL checks.", "quote_verified": True},
                    {"skill": "Git & Testing", "tier": "must_have", "status": "matched", "evidence_quote": "Used Git repositories and Docker test runners for nightly QA suites.", "quote_verified": True},
                    {"skill": "RAG / Vector Databases", "tier": "nice_to_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "Docker", "tier": "nice_to_have", "status": "matched", "evidence_quote": "Docker test runners for nightly QA suites.", "quote_verified": True},
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["FastAPI", "LLM APIs / Prompt Engineering", "RAG / Vector Databases"],
                "interview_questions": [
                    "Have you built any production backend APIs beyond QA test scripts?",
                    "What LLM tools or APIs have you experimented with personally?",
                    "Walk through a flaky nightly test suite you stabilized with Docker.",
                ],
                "outreach_email": "Hi Arjun,\n\nThanks for applying to the Junior AI Engineer role. Could you share any backend Python or LLM repositories you've built?\n\nBest,\nHiring Team",
                "rejection_email": "Hi Arjun,\n\nThank you for applying. We're prioritizing hands-on FastAPI and LLM application development for this role and wish you the best.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
    ]

    em_candidates = [
        (
            "meera_subramanian_resume.pdf",
            "LinkedIn Jobs",
            "Interview Scheduled",
            "Panel scheduled for Thursday.",
            (
                "Meera Subramanian | meera.subramanian@example.com | Bengaluru\n"
                "Engineering Manager, AI Platform at CloudPulse (2021-2026)\n"
                "Scaled AI Platform org from 7 to 18 engineers across retrieval, evals, and data engineering.\n"
                "Led Hiring & Coaching programs promoting 4 senior engineers to staff and tech lead roles.\n"
                "Owned Cross-Functional Delivery & OKRs with Product and Security achieving 98% roadmap reliability.\n"
                "Defined AI Roadmap & Eval Governance policy enforcing deterministic citation checks pre-deploy.\n"
                "Architected Python / System Architecture review boards for high-throughput FastAPI microservices.\n"
                "Monitored Hiring Process Metrics quarterly to streamline panel calibration."
            ),
            {
                "candidate_name": "Meera Subramanian",
                "candidate_email": "meera.subramanian@example.com",
                "overall_score": 92,
                "verdict": "Strong Interview",
                "one_line_summary": "Scaled an 18-engineer AI Platform org with deterministic eval governance and strong Python architecture depth.",
                "past_experience_summary": [
                    "Engineering Manager, AI Platform at CloudPulse (2021-2026): Scaled org from 7 to 18 engineers and promoted 4 tech leads.",
                    "Staff Backend Engineer at DataGrid India (2017-2021): Owned distributed Python APIs and PostgreSQL indexing strategy.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Org Scaling (15+ eng)",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Scaled AI Platform org from 7 to 18 engineers across retrieval, evals, and data engineering.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring & Coaching",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Led Hiring & Coaching programs promoting 4 senior engineers to staff and tech lead roles.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Cross-Functional Delivery & OKRs",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Owned Cross-Functional Delivery & OKRs with Product and Security achieving 98% roadmap reliability.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "AI Roadmap & Eval Governance",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Defined AI Roadmap & Eval Governance policy enforcing deterministic citation checks pre-deploy.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Python / System Architecture",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Architected Python / System Architecture review boards for high-throughput FastAPI microservices.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring Process Metrics",
                        "tier": "nice_to_have",
                        "status": "partial",
                        "evidence_quote": "Monitored Hiring Process Metrics quarterly to streamline panel calibration.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["Limited detail on specific funnel conversion targets."],
                "interview_questions": [
                    "How did you handle under-performers while scaling from 7 to 18 engineers at CloudPulse?",
                    "Walk through a release blocked by your deterministic AI eval governance policy.",
                    "Which hiring process metrics moved the needle most on engineering candidate quality?",
                ],
                "outreach_email": (
                    "Hi Meera,\n\n"
                    "We were thoroughly impressed by your work scaling CloudPulse's AI Platform org to 18 engineers "
                    "and championing deterministic eval governance.\n\n"
                    "We'd love to invite you to meet our VP of Engineering this week.\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Meera,\n\n"
                    "Thank you for speaking with us about the Engineering Manager role. We appreciate your time "
                    "and will stay in touch for future leadership roles.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "siddharth_rao_resume.pdf",
            "Indeed India",
            "Shortlisted",
            "",
            (
                "Siddharth Rao | siddharth.rao@example.com | Hyderabad\n"
                "Senior Engineering Manager at PayBridge Tech (2020-2026)\n"
                "Managed 16 engineers across two payments reliability and analytics squads.\n"
                "Partnered with Talent Acquisition on structured rubrics, hiring 14 engineers and coaching 2 EM interns.\n"
                "Delivered quarterly OKRs across Product, Risk, and Compliance with zero P0 regressions.\n"
                "Led initial pilot for AI-assisted support triage and evaluation scorecards.\n"
                "Previously backend tech lead designing Python/Go services and system architecture blueprints.\n"
                "Built monthly dashboards tracking offer acceptance rate and interview turnaround time."
            ),
            {
                "candidate_name": "Siddharth Rao",
                "candidate_email": "siddharth.rao@example.com",
                "overall_score": 84,
                "verdict": "Strong Interview",
                "one_line_summary": "Seasoned manager of 16 engineers with strong OKR execution and hiring metrics; AI governance experience is emerging.",
                "past_experience_summary": [
                    "Senior Engineering Manager at PayBridge Tech (2020-2026): Managed 16 engineers across payments and analytics squads.",
                    "Backend Tech Lead (2016-2020): Designed Python and Go service architectures for financial reconciliation.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Org Scaling (15+ eng)",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Managed 16 engineers across two payments reliability and analytics squads.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring & Coaching",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "hiring 14 engineers and coaching 2 EM interns.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Cross-Functional Delivery & OKRs",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Delivered quarterly OKRs across Product, Risk, and Compliance with zero P0 regressions.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "AI Roadmap & Eval Governance",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Led initial pilot for AI-assisted support triage and evaluation scorecards.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Python / System Architecture",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "designing Python/Go services and system architecture blueprints.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring Process Metrics",
                        "tier": "nice_to_have",
                        "status": "partial",
                        "evidence_quote": "tracking offer acceptance rate and interview turnaround time.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["Needs deeper exposure to production LLM eval governance at scale."],
                "interview_questions": [
                    "How did you design evaluation scorecards for your AI-assisted support triage pilot?",
                    "Describe a time two squads disagreed on quarterly OKRs and how you resolved it.",
                    "What signals do you track to ensure hiring calibration stays consistent across 14+ hires?",
                ],
                "outreach_email": (
                    "Hi Siddharth,\n\n"
                    "Thanks for applying to the Engineering Manager role. Your experience leading 16 engineers "
                    "and driving structured hiring at PayBridge stood out. Let's schedule an introductory call!\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Siddharth,\n\n"
                    "Thank you for applying. We appreciate your leadership background and will keep in touch.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 0,
            },
        ),
        (
            "vikram_desai_resume.pdf",
            "Foundit",
            "New",
            "",
            (
                "Vikram Desai | vikram.desai@example.com | Gurugram\n"
                "Engineering Manager at RetailOps Corp (2022-2026)\n"
                "Led a team of 9 engineers maintaining inventory APIs and reporting pipelines.\n"
                "Hired 5 backend engineers and ran bi-weekly 1:1 mentoring sessions.\n"
                "Coordinated release schedules across Product and QA stakeholders.\n"
                "Built monthly hiring pipeline summary decks in Google Sheets."
            ),
            {
                "candidate_name": "Vikram Desai",
                "candidate_email": "vikram.desai@example.com",
                "overall_score": 59,
                "verdict": "Human Review",
                "one_line_summary": "Solid small-team manager (9 engineers); lacks 15+ org scale and has 1 unverified AI governance claim.",
                "past_experience_summary": [
                    "Engineering Manager at RetailOps Corp (2022-2026): Led 9 engineers maintaining inventory APIs and reporting.",
                    "Senior Software Engineer at MetroSys (2017-2022): Built enterprise REST integrations.",
                ],
                "skill_breakdown": [
                    {
                        "skill": "Org Scaling (15+ eng)",
                        "tier": "must_have",
                        "status": "partial",
                        "evidence_quote": "Led a team of 9 engineers maintaining inventory APIs and reporting pipelines.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring & Coaching",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Hired 5 backend engineers and ran bi-weekly 1:1 mentoring sessions.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Cross-Functional Delivery & OKRs",
                        "tier": "must_have",
                        "status": "matched",
                        "evidence_quote": "Coordinated release schedules across Product and QA stakeholders.",
                        "quote_verified": True,
                    },
                    {
                        "skill": "AI Roadmap & Eval Governance",
                        "tier": "must_have",
                        "status": "missing",
                        "evidence_quote": "Architected company-wide LLM evaluation governance council across 40 engineers.",
                        "quote_verified": False,
                    },
                    {
                        "skill": "Python / System Architecture",
                        "tier": "nice_to_have",
                        "status": "missing",
                        "evidence_quote": "",
                        "quote_verified": True,
                    },
                    {
                        "skill": "Hiring Process Metrics",
                        "tier": "nice_to_have",
                        "status": "matched",
                        "evidence_quote": "Built monthly hiring pipeline summary decks in Google Sheets.",
                        "quote_verified": True,
                    },
                ],
                "triggered_dealbreakers": [],
                "red_flags": ["1 unverified AI governance claim flagged for manual verification."],
                "key_gaps": ["Org scale below 15 engineers", "No verified AI evaluation roadmap work"],
                "interview_questions": [
                    "How would you adapt your management cadence when scaling from 9 engineers to 15+ across multiple squads?",
                    "Can you clarify what hands-on experience you have with AI roadmap planning or model evaluation?",
                    "What hiring metrics did you include in your monthly summary decks?",
                ],
                "outreach_email": (
                    "Hi Vikram,\n\n"
                    "Thank you for applying to our Engineering Manager position. We'd like to arrange a quick screen "
                    "to discuss your team scaling and cross-functional delivery experience.\n\n"
                    "Best,\nHiring Team"
                ),
                "rejection_email": (
                    "Hi Vikram,\n\n"
                    "Thank you for applying. We're prioritizing leaders with 15+ engineer org scale and AI eval "
                    "governance right now, and wish you the best in your search.\n\n"
                    "Best,\nHiring Team"
                ),
                "unverified_quote_count": 1,
            },
        ),
        (
            "kavya_krishnan_resume.pdf",
            "Hirist",
            "New",
            "",
            (
                "Kavya Krishnan | kavya.krishnan@example.com | Chennai\n"
                "Engineering Manager, Search & ML at CartPulse (2020-2026)\n"
                "Grew search and ML engineering team to 17 engineers across two product hubs.\n"
                "Hired 11 engineers and coached 3 senior engineers into tech lead positions.\n"
                "Partnered with Product and Design on quarterly OKRs delivering 95% on-time launches.\n"
                "Led Python / System Architecture reviews for low-latency ranking services.\n"
                "Tracked interview turnaround time and offer acceptance metrics quarterly."
            ),
            {
                "candidate_name": "Kavya Krishnan",
                "candidate_email": "kavya.krishnan@example.com",
                "overall_score": 75,
                "verdict": "Strong Interview",
                "one_line_summary": "Scaled a 17-engineer Search/ML team with strong hiring and OKR rigor; AI eval governance is not yet documented.",
                "past_experience_summary": [
                    "Engineering Manager at CartPulse (2020-2026): Grew Search & ML org to 17 engineers and promoted 3 tech leads.",
                    "Senior Backend Engineer at Streamline Labs (2016-2020): Built Python ranking services and PostgreSQL ingestion.",
                ],
                "skill_breakdown": [
                    {"skill": "Org Scaling (15+ eng)", "tier": "must_have", "status": "matched", "evidence_quote": "Grew search and ML engineering team to 17 engineers across two product hubs.", "quote_verified": True},
                    {"skill": "Hiring & Coaching", "tier": "must_have", "status": "matched", "evidence_quote": "Hired 11 engineers and coached 3 senior engineers into tech lead positions.", "quote_verified": True},
                    {"skill": "Cross-Functional Delivery & OKRs", "tier": "must_have", "status": "matched", "evidence_quote": "Partnered with Product and Design on quarterly OKRs delivering 95% on-time launches.", "quote_verified": True},
                    {"skill": "AI Roadmap & Eval Governance", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "Python / System Architecture", "tier": "nice_to_have", "status": "matched", "evidence_quote": "Led Python / System Architecture reviews for low-latency ranking services.", "quote_verified": True},
                    {"skill": "Hiring Process Metrics", "tier": "nice_to_have", "status": "partial", "evidence_quote": "Tracked interview turnaround time and offer acceptance metrics quarterly.", "quote_verified": True},
                ],
                "triggered_dealbreakers": [],
                "red_flags": [],
                "key_gaps": ["AI Roadmap & Eval Governance"],
                "interview_questions": [
                    "How have you approached model evaluation and release gates for your ML ranking systems?",
                    "Tell us about coaching the 3 senior engineers into tech lead roles.",
                    "Which hiring metric revealed the biggest bottleneck in your CartPulse funnel?",
                ],
                "outreach_email": "Hi Kavya,\n\nWe were impressed by your leadership scaling CartPulse's Search & ML org to 17 engineers. We'd love to invite you for a 45-minute leadership conversation this week.\n\nBest,\nHiring Team",
                "rejection_email": "Hi Kavya,\n\nThank you for applying for the Engineering Manager role. We appreciate your time and will keep in touch.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
        (
            "amitabh_joshi_resume.pdf",
            "Wellfound",
            "Rejected",
            "Less than 2 yrs direct people management.",
            (
                "Amitabh Joshi | amitabh.joshi@example.com | Noida\n"
                "Tech Lead at NovaSaaS (2024-2026)\n"
                "Mentored 4 junior developers and ran weekly architecture reviews in Python.\n"
                "Coordinated sprint delivery across Product and QA teams using quarterly OKRs.\n"
                "Explored LLM evaluation prompts for internal bug triage.\n"
                "Participated in technical interviews and submitted feedback scorecards."
            ),
            {
                "candidate_name": "Amitabh Joshi",
                "candidate_email": "amitabh.joshi@example.com",
                "overall_score": 34,
                "verdict": "Low Fit",
                "one_line_summary": "Strong IC tech lead, but under 2 years of direct people management triggers a dealbreaker.",
                "past_experience_summary": [
                    "Tech Lead at NovaSaaS (2024-2026): Mentored 4 junior devs and led Python architecture reviews.",
                    "Senior Software Engineer at QuickBill (2019-2024): Built billing APIs and SQL reporting.",
                ],
                "skill_breakdown": [
                    {"skill": "Org Scaling (15+ eng)", "tier": "must_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                    {"skill": "Hiring & Coaching", "tier": "must_have", "status": "matched", "evidence_quote": "Mentored 4 junior developers and ran weekly architecture reviews in Python.", "quote_verified": True},
                    {"skill": "Cross-Functional Delivery & OKRs", "tier": "must_have", "status": "matched", "evidence_quote": "Coordinated sprint delivery across Product and QA teams using quarterly OKRs.", "quote_verified": True},
                    {"skill": "AI Roadmap & Eval Governance", "tier": "must_have", "status": "partial", "evidence_quote": "Explored LLM evaluation prompts for internal bug triage.", "quote_verified": True},
                    {"skill": "Python / System Architecture", "tier": "nice_to_have", "status": "matched", "evidence_quote": "ran weekly architecture reviews in Python.", "quote_verified": True},
                    {"skill": "Hiring Process Metrics", "tier": "nice_to_have", "status": "missing", "evidence_quote": "", "quote_verified": True},
                ],
                "triggered_dealbreakers": ["Less than 2 years of direct engineering people management"],
                "red_flags": ["Direct people management experience is below the 2-year minimum."],
                "key_gaps": ["Org Scaling (15+ eng)", "Hiring Process Metrics"],
                "interview_questions": [
                    "How much formal direct-report management (reviews, comp, hiring) have you owned?",
                    "Would you consider a Staff IC role while building management tenure?",
                    "How did you evaluate prompt quality in your bug triage pilot?",
                ],
                "outreach_email": "Hi Amitabh,\n\nThank you for applying to the Engineering Manager role. Your Python tech-lead experience is strong, and we'd be glad to keep you in mind for Staff IC roles.\n\nBest,\nHiring Team",
                "rejection_email": "Hi Amitabh,\n\nThank you for your interest in the Engineering Manager role. We require at least 2 years of direct engineering people management for this opening, and appreciate you applying.\n\nBest,\nHiring Team",
                "unverified_quote_count": 0,
            },
        ),
    ]

    existing_junior_files = {c["filename"] for c in list_candidates_for_role(junior_role_id)}
    existing_em_files = {c["filename"] for c in list_candidates_for_role(em_role_id)}
    seeded_count = 0

    for filename, portal, stage, note, resume_text, evaluation in junior_candidates:
        if filename in existing_junior_files:
            continue
        eval_id = create_application(junior_role_id, filename, source_portal=portal, resume_text=resume_text)
        save_evaluation_result(eval_id, evaluation)
        update_evaluation_stage(eval_id, stage, note)
        seeded_count += 1

    for filename, portal, stage, note, resume_text, evaluation in em_candidates:
        if filename in existing_em_files:
            continue
        eval_id = create_application(em_role_id, filename, source_portal=portal, resume_text=resume_text)
        save_evaluation_result(eval_id, evaluation)
        update_evaluation_stage(eval_id, stage, note)
        seeded_count += 1

    return {
        "status": "seeded" if (projects_created or seeded_count) else "already_seeded",
        "message": "Demo data loaded." if (projects_created or seeded_count) else "Demo data is already loaded.",
        "projects_created": projects_created,
        "role_id": junior_role_id,
        "role_ids": [junior_role_id, em_role_id],
        "role_title": junior_ai_pkg["rubric"]["role_title"],
        "seeded_count": seeded_count,
    }
