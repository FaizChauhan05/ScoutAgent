import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "scoutagent.db"

APPROVED_PORTALS = [
    "Naukri.com",
    "Hirist",
    "Wellfound",
    "LinkedIn Jobs",
    "Indeed India",
    "Foundit",
]


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS projects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Hiring',
                target_date TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role_title TEXT NOT NULL,
                jd_text TEXT NOT NULL,
                rubric_json TEXT NOT NULL,
                linkedin_post TEXT NOT NULL,
                concise_post TEXT NOT NULL,
                platforms_json TEXT NOT NULL,
                project_id INTEGER,
                posted_portals TEXT DEFAULT '[]',
                portal_urls TEXT DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects (id) ON DELETE SET NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS evaluations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                candidate_name TEXT,
                overall_score INTEGER,
                verdict TEXT,
                status TEXT NOT NULL DEFAULT 'queued',
                evaluation_json TEXT,
                error_msg TEXT,
                recruiter_stage TEXT NOT NULL DEFAULT 'New',
                recruiter_note TEXT DEFAULT '',
                resume_text TEXT DEFAULT '',
                source_portal TEXT DEFAULT 'Direct Upload',
                interview_at TEXT DEFAULT '',
                interview_duration_min INTEGER DEFAULT 45,
                interview_link TEXT DEFAULT '',
                interview_notes TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                FOREIGN KEY (role_id) REFERENCES roles (id) ON DELETE CASCADE
            )
        """)

        # Safe migrations for existing scoutagent.db files
        migrations = [
            "ALTER TABLE roles ADD COLUMN project_id INTEGER",
            "ALTER TABLE roles ADD COLUMN posted_portals TEXT DEFAULT '[]'",
            "ALTER TABLE roles ADD COLUMN portal_urls TEXT DEFAULT '{}'",
            "ALTER TABLE evaluations ADD COLUMN recruiter_stage TEXT NOT NULL DEFAULT 'New'",
            "ALTER TABLE evaluations ADD COLUMN recruiter_note TEXT DEFAULT ''",
            "ALTER TABLE evaluations ADD COLUMN resume_text TEXT DEFAULT ''",
            "ALTER TABLE evaluations ADD COLUMN source_portal TEXT DEFAULT 'Direct Upload'",
            "ALTER TABLE evaluations ADD COLUMN interview_at TEXT DEFAULT ''",
            "ALTER TABLE evaluations ADD COLUMN interview_duration_min INTEGER DEFAULT 45",
            "ALTER TABLE evaluations ADD COLUMN interview_link TEXT DEFAULT ''",
            "ALTER TABLE evaluations ADD COLUMN interview_notes TEXT DEFAULT ''",
        ]
        for stmt in migrations:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass
        conn.commit()


def _parse_json(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _row_to_role(row: sqlite3.Row, include_jd: bool = False) -> dict:
    item = {
        "id": row["id"],
        "role_title": row["role_title"],
        "rubric": _parse_json(row["rubric_json"], {}),
        "linkedin_post": row["linkedin_post"],
        "concise_job_board_post": row["concise_post"],
        "recommended_platforms": _parse_json(row["platforms_json"], []),
        "project_id": row["project_id"] if "project_id" in row.keys() else None,
        "posted_portals": _parse_json(row["posted_portals"] if "posted_portals" in row.keys() else "[]", []),
        "portal_urls": _parse_json(row["portal_urls"] if "portal_urls" in row.keys() else "{}", {}),
        "created_at": row["created_at"],
    }
    if include_jd:
        item["jd_text"] = row["jd_text"]
    if "candidate_count" in row.keys():
        item["candidate_count"] = row["candidate_count"]
    return item


# --- Projects CRUD ---
def create_project(
    name: str,
    description: str = "",
    status: str = "Hiring",
    target_date: str = "",
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO projects (name, description, status, target_date, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name.strip(), description.strip(), status.strip() or "Hiring", target_date.strip(), now),
        )
        conn.commit()
        return cur.lastrowid


def get_project(project_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if not row:
        return None
    return dict(row)


def list_projects_with_roles() -> list[dict]:
    with get_conn() as conn:
        projects = conn.execute("SELECT * FROM projects ORDER BY id DESC").fetchall()
        role_rows = conn.execute(
            """
            SELECT
                r.*,
                COUNT(e.id) AS total_applied,
                SUM(CASE WHEN e.status = 'completed' THEN 1 ELSE 0 END) AS screened_count,
                SUM(CASE WHEN e.recruiter_stage IN ('Shortlisted', 'Interview Scheduled') THEN 1 ELSE 0 END) AS shortlisted_count,
                SUM(CASE WHEN e.verdict = 'Strong Interview' AND e.status = 'completed' THEN 1 ELSE 0 END) AS strong_count
            FROM roles r
            LEFT JOIN evaluations e ON e.role_id = r.id
            GROUP BY r.id
            ORDER BY r.id DESC
            """
        ).fetchall()

    roles_by_project: dict[int, list[dict]] = {}
    for r in role_rows:
        pid = r["project_id"]
        if pid is None:
            continue
        role_summary = {
            "id": r["id"],
            "role_title": r["role_title"],
            "experience_level": _parse_json(r["rubric_json"], {}).get("experience_level", ""),
            "posted_portals": _parse_json(r["posted_portals"], []),
            "total_applied": int(r["total_applied"] or 0),
            "screened_count": int(r["screened_count"] or 0),
            "shortlisted_count": int(r["shortlisted_count"] or 0),
            "strong_count": int(r["strong_count"] or 0),
        }
        roles_by_project.setdefault(pid, []).append(role_summary)

    out = []
    for p in projects:
        linked = roles_by_project.get(p["id"], [])
        out.append({
            "id": p["id"],
            "name": p["name"],
            "description": p["description"] or "",
            "status": p["status"] or "Hiring",
            "target_date": p["target_date"] or "",
            "created_at": p["created_at"],
            "roles": linked,
            "role_count": len(linked),
            "total_applied": sum(r["total_applied"] for r in linked),
            "total_screened": sum(r["screened_count"] for r in linked),
            "total_shortlisted": sum(r["shortlisted_count"] for r in linked),
        })
    return out


def update_project(
    project_id: int,
    name: str | None = None,
    description: str | None = None,
    status: str | None = None,
    target_date: str | None = None,
) -> bool:
    fields = []
    params = []
    if name is not None:
        fields.append("name = ?")
        params.append(name.strip())
    if description is not None:
        fields.append("description = ?")
        params.append(description.strip())
    if status is not None:
        fields.append("status = ?")
        params.append(status.strip())
    if target_date is not None:
        fields.append("target_date = ?")
        params.append(target_date.strip())
    if not fields:
        return get_project(project_id) is not None
    params.append(project_id)
    with get_conn() as conn:
        cur = conn.execute(f"UPDATE projects SET {', '.join(fields)} WHERE id = ?", tuple(params))
        conn.commit()
        return cur.rowcount > 0


def delete_project(project_id: int) -> bool:
    with get_conn() as conn:
        conn.execute("UPDATE roles SET project_id = NULL WHERE project_id = ?", (project_id,))
        cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.commit()
        return cur.rowcount > 0


def link_role_to_project(role_id: int, project_id: int | None) -> bool:
    with get_conn() as conn:
        cur = conn.execute("UPDATE roles SET project_id = ? WHERE id = ?", (project_id, role_id))
        conn.commit()
        return cur.rowcount > 0


def update_role_posted_portals(
    role_id: int,
    portals: list[str],
    portal_urls: dict | None = None,
) -> bool:
    with get_conn() as conn:
        if portal_urls is None:
            cur = conn.execute(
                "UPDATE roles SET posted_portals = ? WHERE id = ?",
                (json.dumps(portals), role_id),
            )
        else:
            cur = conn.execute(
                "UPDATE roles SET posted_portals = ?, portal_urls = ? WHERE id = ?",
                (json.dumps(portals), json.dumps(portal_urls), role_id),
            )
        conn.commit()
        return cur.rowcount > 0


# --- Roles CRUD ---
def create_role(
    jd_text: str,
    role_package: dict,
    project_id: int | None = None,
    posted_portals: list[str] | None = None,
    portal_urls: dict | None = None,
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    rubric = role_package["rubric"]
    concise = role_package.get("concise_job_board_post") or role_package.get("concise_job_post") or ""
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO roles (
                role_title, jd_text, rubric_json, linkedin_post, concise_post,
                platforms_json, project_id, posted_portals, portal_urls, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rubric["role_title"],
                jd_text,
                json.dumps(rubric),
                role_package.get("linkedin_post", ""),
                concise,
                json.dumps(role_package.get("recommended_platforms", [])),
                project_id,
                json.dumps(posted_portals or []),
                json.dumps(portal_urls or {}),
                now,
            ),
        )
        conn.commit()
        return cur.lastrowid


def list_roles() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT r.*, COUNT(e.id) AS candidate_count
            FROM roles r
            LEFT JOIN evaluations e ON e.role_id = r.id
            GROUP BY r.id
            ORDER BY r.id DESC
            """
        ).fetchall()
    return [_row_to_role(row, include_jd=False) for row in rows]


def get_role(role_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM roles WHERE id = ?", (role_id,)).fetchone()
    if not row:
        return None
    return _row_to_role(row, include_jd=True)


def delete_role(role_id: int) -> bool:
    with get_conn() as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM evaluations WHERE role_id = ?", (role_id,))
        cur = conn.execute("DELETE FROM roles WHERE id = ?", (role_id,))
        conn.commit()
        return cur.rowcount > 0


# --- Evaluations CRUD ---
def create_application(
    role_id: int,
    filename: str,
    source_portal: str = "Direct Upload",
    resume_text: str = "",
) -> int:
    now = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO evaluations (role_id, filename, status, source_portal, resume_text, created_at)
            VALUES (?, ?, 'queued', ?, ?, ?)
            """,
            (role_id, filename, source_portal or "Direct Upload", resume_text or "", now),
        )
        conn.commit()
        return cur.lastrowid


def set_application_status(eval_id: int, status: str, error_msg: str | None = None):
    with get_conn() as conn:
        conn.execute(
            "UPDATE evaluations SET status = ?, error_msg = ? WHERE id = ?",
            (status, error_msg, eval_id),
        )
        conn.commit()


def save_evaluation_result(eval_id: int, evaluation: dict):
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE evaluations
            SET candidate_name = ?,
                overall_score = ?,
                verdict = ?,
                status = 'completed',
                evaluation_json = ?,
                error_msg = NULL
            WHERE id = ?
            """,
            (
                evaluation.get("candidate_name", ""),
                evaluation.get("overall_score", 0),
                evaluation.get("verdict", "Human Review"),
                json.dumps(evaluation),
                eval_id,
            ),
        )
        conn.commit()


def update_evaluation_stage(eval_id: int, stage: str, note: str | None = None) -> bool:
    with get_conn() as conn:
        if note is None:
            cur = conn.execute(
                "UPDATE evaluations SET recruiter_stage = ? WHERE id = ?",
                (stage, eval_id),
            )
        else:
            cur = conn.execute(
                "UPDATE evaluations SET recruiter_stage = ?, recruiter_note = ? WHERE id = ?",
                (stage, note, eval_id),
            )
        conn.commit()
        return cur.rowcount > 0


def schedule_interview(
    eval_id: int,
    interview_at: str,
    duration_min: int = 45,
    meeting_link: str = "",
    notes: str = "",
) -> bool:
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE evaluations
            SET interview_at = ?,
                interview_duration_min = ?,
                interview_link = ?,
                interview_notes = ?,
                recruiter_stage = 'Interview Scheduled'
            WHERE id = ?
            """,
            (
                interview_at.strip(),
                int(duration_min or 45),
                (meeting_link or "").strip(),
                (notes or "").strip(),
                eval_id,
            ),
        )
        conn.commit()
        return cur.rowcount > 0


def delete_evaluation(eval_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM evaluations WHERE id = ?", (eval_id,))
        conn.commit()
        return cur.rowcount > 0


def _row_to_evaluation(row: sqlite3.Row, include_resume_text: bool = False) -> dict:
    item = {
        "id": row["id"],
        "role_id": row["role_id"],
        "filename": row["filename"],
        "status": row["status"],
        "error_msg": row["error_msg"],
        "created_at": row["created_at"],
    }
    if row["evaluation_json"]:
        item.update(_parse_json(row["evaluation_json"], {}))
    else:
        item.update({
            "candidate_name": row["candidate_name"] or row["filename"],
            "overall_score": row["overall_score"] or 0,
            "verdict": row["verdict"] or row["status"].capitalize(),
            "one_line_summary": (
                "Waiting for background screening worker..."
                if row["status"] == "queued"
                else "Evaluating resume against role rubric..."
            ),
        })
    item["recruiter_stage"] = row["recruiter_stage"] or "New"
    item["recruiter_note"] = row["recruiter_note"] or ""
    item["source_portal"] = (row["source_portal"] if "source_portal" in row.keys() else None) or "Direct Upload"
    item["interview_at"] = (row["interview_at"] if "interview_at" in row.keys() else "") or ""
    item["interview_duration_min"] = int((row["interview_duration_min"] if "interview_duration_min" in row.keys() else 45) or 45)
    item["interview_link"] = (row["interview_link"] if "interview_link" in row.keys() else "") or ""
    item["interview_notes"] = (row["interview_notes"] if "interview_notes" in row.keys() else "") or ""
    if include_resume_text:
        item["resume_text"] = (row["resume_text"] if "resume_text" in row.keys() else "") or ""
    else:
        item["has_resume_text"] = bool((row["resume_text"] if "resume_text" in row.keys() else "") or "")
    return item


def get_evaluation(eval_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM evaluations WHERE id = ?", (eval_id,)).fetchone()
    if not row:
        return None
    return _row_to_evaluation(row, include_resume_text=True)


def list_candidates_for_role(role_id: int, include_resume_text: bool = False) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM evaluations
            WHERE role_id = ?
            ORDER BY
                CASE status
                    WHEN 'completed' THEN 1
                    WHEN 'processing' THEN 2
                    WHEN 'queued' THEN 3
                    ELSE 4
                END,
                COALESCE(overall_score, -1) DESC,
                id DESC
            """,
            (role_id,),
        ).fetchall()
    return [_row_to_evaluation(row, include_resume_text=include_resume_text) for row in rows]


def list_all_evaluations(include_resume_text: bool = False) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT * FROM evaluations
            ORDER BY
                CASE status
                    WHEN 'completed' THEN 1
                    WHEN 'processing' THEN 2
                    WHEN 'queued' THEN 3
                    ELSE 4
                END,
                COALESCE(overall_score, -1) DESC,
                id DESC
            """
        ).fetchall()
    return [_row_to_evaluation(row, include_resume_text=include_resume_text) for row in rows]


def deduplicate_db() -> dict:
    """Safely deduplicate projects (by name), roles (by role_title), and evaluations (by role_id, filename)."""
    with get_conn() as conn:
        before = {
            "projects": conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
            "roles": conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0],
            "evaluations": conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0],
        }

        # 1. Deduplicate projects by name (keep lowest id, remap roles.project_id)
        project_groups = conn.execute(
            "SELECT name, MIN(id) AS keep_id FROM projects GROUP BY name"
        ).fetchall()
        for grp in project_groups:
            conn.execute(
                "UPDATE roles SET project_id = ? WHERE project_id IN (SELECT id FROM projects WHERE name = ? AND id != ?)",
                (grp["keep_id"], grp["name"], grp["keep_id"]),
            )
            conn.execute(
                "DELETE FROM projects WHERE name = ? AND id != ?",
                (grp["name"], grp["keep_id"]),
            )

        # 2. Deduplicate roles by role_title (keep the role with the MOST evaluations, tie-break lowest id)
        role_titles = [
            r[0] for r in conn.execute("SELECT DISTINCT role_title FROM roles").fetchall()
        ]
        for title in role_titles:
            ranked = conn.execute(
                """
                SELECT r.id, COUNT(e.id) AS eval_count
                FROM roles r
                LEFT JOIN evaluations e ON e.role_id = r.id
                WHERE r.role_title = ?
                GROUP BY r.id
                ORDER BY eval_count DESC, r.id ASC
                """,
                (title,),
            ).fetchall()
            if len(ranked) <= 1:
                continue
            dup_ids = [r["id"] for r in ranked[1:]]
            placeholders = ",".join("?" for _ in dup_ids)
            conn.execute(
                f"DELETE FROM evaluations WHERE role_id IN ({placeholders})",
                tuple(dup_ids),
            )
            conn.execute(
                f"DELETE FROM roles WHERE id IN ({placeholders})",
                tuple(dup_ids),
            )

        # 3. Deduplicate evaluations by (role_id, filename) (keep lowest id)
        conn.execute(
            """
            DELETE FROM evaluations
            WHERE id NOT IN (
                SELECT MIN(id) FROM evaluations GROUP BY role_id, filename
            )
            """
        )

        conn.commit()
        after = {
            "projects": conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
            "roles": conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0],
            "evaluations": conn.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0],
        }

    return {
        "before": before,
        "after": after,
        "removed": {k: before[k] - after[k] for k in before},
    }
