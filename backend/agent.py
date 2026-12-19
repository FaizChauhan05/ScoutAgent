import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai.errors import APIError

from schemas import CandidateEvaluation, RolePackage, RoleRubric

load_dotenv()

MODEL_ID = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))


def _call_structured(prompt: str, schema: type, system_instruction: str, max_retries: int = 3):
    last_error = None
    for attempt in range(max_retries):
        try:
            response = client.models.generate_content(
                model=MODEL_ID,
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    response_schema=schema,
                    temperature=0.2,
                ),
            )
            # SDK parses directly into the Pydantic model when valid
            if getattr(response, "parsed", None) is not None:
                return response.parsed
            return schema.model_validate_json(response.text)
        except APIError as e:
            last_error = e
            if e.code in (429, 500, 503) and attempt < max_retries - 1:
                time.sleep(2 ** attempt)
                continue
            raise
    raise last_error


def build_role_package(jd_text: str) -> RolePackage:
    system_instruction = (
        "You are an expert technical recruiter. Given a raw Job Description, extract a crisp "
        "evaluation rubric, draft two ready-to-publish job posts (one engaging LinkedIn post "
        "and one concise job-board post), and recommend the best platforms to post it on "
        "with a 1-line reason each."
    )
    prompt = f"Analyze this Job Description and build the role package:\n\n{jd_text}"
    return _call_structured(prompt, RolePackage, system_instruction)


def evaluate_candidate(resume_text: str, rubric: RoleRubric, filename: str = "") -> CandidateEvaluation:
    system_instruction = (
        "You are a strict, evidence-based HR recruiter agent. Evaluate the candidate resume "
        "ONLY against the provided RoleRubric. For every skill you mark as 'matched' or 'partial', "
        "you MUST provide a short verbatim evidence_quote copied directly from the resume text. "
        "If no evidence exists, mark it 'missing' and leave evidence_quote empty. "
        "Never fabricate skills or experience. Write 3 interview questions that probe their "
        "specific gaps or vague claims, and a short personalized outreach email."
    )
    prompt = (
        f"ROLE RUBRIC:\n{rubric.model_dump_json(indent=2)}\n\n"
        f"RESUME FILE: {filename}\n"
        f"RESUME TEXT:\n{resume_text}"
    )
    return _call_structured(prompt, CandidateEvaluation, system_instruction)


def evaluate_batch(
    resumes: list[tuple[str, str]], rubric: RoleRubric, max_workers: int = 4
) -> list[CandidateEvaluation]:
    """resumes: list of (filename, resume_text). Returns list sorted by overall_score desc."""
    results: list[CandidateEvaluation] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(evaluate_candidate, text, rubric, name): name
            for name, text in resumes
            if text.strip()
        }
        for future in as_completed(future_map):
            results.append(future.result())

    results.sort(key=lambda c: c.overall_score, reverse=True)
    return results