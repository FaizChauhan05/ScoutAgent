import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai.errors import APIError

from backend.schema import (
    CandidateEvaluation,
    RolePackage,
    RoleRubric,
    RubricWeights,
)

load_dotenv()

MODEL_ID = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
FALLBACK_MODEL_ID = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-2.5-flash")
client = genai.Client(api_key=os.environ.get("GEMINI_API_KEY"))


def _normalize(text: str) -> str:
    """Collapse whitespace and lowercase for reliable substring quote checks."""
    return re.sub(r"\s+", " ", text).strip().lower()


def mask_pii_for_blind_screening(resume_text: str, candidate_hint: str = "") -> str:
    """Scrub basic PII and name headers before sending resume text to the LLM."""
    scrubbed = resume_text
    # Emails
    scrubbed = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[EMAIL]", scrubbed)
    # Phone numbers (simple international/local pattern)
    scrubbed = re.sub(r"\+?\d[\d\s\-()]{8,}\d", "[PHONE]", scrubbed)
    # URLs (LinkedIn, GitHub, portfolios)
    scrubbed = re.sub(r"https?://\S+|www\.\S+", "[LINK]", scrubbed)
    # Graduation / birth years (1980-2029)
    scrubbed = re.sub(r"\b(19[89]\d|20[0-2]\d)\b", "[YEAR]", scrubbed)
    if candidate_hint and len(candidate_hint) > 2:
        scrubbed = re.sub(re.escape(candidate_hint), "[CANDIDATE]", scrubbed, flags=re.IGNORECASE)

    # Redact common "First Last | ..." or standalone name header on the first line
    lines = scrubbed.splitlines()
    if lines:
        first = lines[0]
        if "|" in first:
            parts = first.split("|")
            parts[0] = "[CANDIDATE] "
            lines[0] = "|".join(parts)
        elif len(first.split()) <= 4 and not any(ch in first for ch in ".:;"):
            lines[0] = "[CANDIDATE]"
    return "\n".join(lines)


def _verify_quotes_and_score(
    evaluation: CandidateEvaluation,
    source_text: str,
    weights: RubricWeights,
    rubric: RoleRubric,
) -> CandidateEvaluation:
    """Anti-hallucination quote check + deterministic score calculation."""
    norm_source = _normalize(source_text)
    norm_must = {_normalize(s) for s in rubric.must_have_skills}
    norm_nice = {_normalize(s) for s in rubric.nice_to_have_skills}
    unverified_count = 0

    must_total, must_points = 0.0, 0.0
    nice_total, nice_points = 0.0, 0.0

    for item in evaluation.skill_breakdown:
        # Enforce authoritative tier from the rubric
        norm_skill = _normalize(item.skill)
        if norm_skill in norm_must:
            item.tier = "must_have"
        elif norm_skill in norm_nice:
            item.tier = "nice_to_have"

        if item.status in ("matched", "partial") and item.evidence_quote.strip():
            norm_quote = _normalize(item.evidence_quote)
            is_real = norm_quote in norm_source
            item.quote_verified = is_real
            if not is_real:
                unverified_count += 1
                effective_status = "missing"
            else:
                effective_status = item.status
        elif item.status in ("matched", "partial") and not item.evidence_quote.strip():
            item.quote_verified = False
            unverified_count += 1
            effective_status = "missing"
        else:
            item.quote_verified = True
            effective_status = "missing"

        pts = 1.0 if effective_status == "matched" else (0.5 if effective_status == "partial" else 0.0)
        if item.tier == "must_have":
            must_total += 1.0
            must_points += pts
        else:
            nice_total += 1.0
            nice_points += pts

    must_score = (must_points / must_total) if must_total > 0 else 0.0
    nice_score = (nice_points / nice_total) if nice_total > 0 else 0.0

    raw_score = (must_score * weights.must_have_weight + nice_score * weights.nice_to_have_weight) * 100
    penalty = len(evaluation.triggered_dealbreakers) * weights.dealbreaker_penalty
    final_score = max(0, min(100, round(raw_score - penalty)))

    evaluation.overall_score = final_score
    evaluation.unverified_quote_count = unverified_count

    if final_score >= 75 and not evaluation.triggered_dealbreakers:
        evaluation.verdict = "Strong Interview"
    elif final_score >= 45:
        evaluation.verdict = "Human Review"
    else:
        evaluation.verdict = "Low Fit"

    return evaluation


def _call_structured(prompt: str, schema: type, system_instruction: str, max_retries: int = 3):
    models_to_try = [MODEL_ID, FALLBACK_MODEL_ID]
    last_error = None

    for model in models_to_try:
        for attempt in range(max_retries):
            try:
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        response_mime_type="application/json",
                        response_schema=schema,
                        temperature=0.1,
                    ),
                )
                if getattr(response, "parsed", None) is not None:
                    return response.parsed
                return schema.model_validate_json(response.text)
            except APIError as e:
                last_error = e
                if e.code in (429, 500, 503):
                    if attempt < max_retries - 1:
                        wait = 2 * (attempt + 1)
                        print(f"[{model}] {e.code} busy, retrying in {wait}s...")
                        time.sleep(wait)
                        continue
                    print(f"[{model}] exhausted retries, trying fallback model...")
                    break
                raise
    raise last_error


def build_role_package(jd_text: str) -> RolePackage:
    system_instruction = (
        "You are an expert technical recruiter. Given a raw Job Description, extract a crisp "
        "evaluation rubric (must-have skills, nice-to-have skills, dealbreakers, experience level), "
        "draft two ready-to-publish job posts (one engaging LinkedIn post and one concise job-board post), "
        "and recommend the best platforms to post it on with a 1-line reason each."
    )
    prompt = f"Analyze this Job Description and build the role package:\n\n{jd_text}"
    return _call_structured(prompt, RolePackage, system_instruction)


def evaluate_candidate(
    resume_text: str,
    rubric: RoleRubric,
    filename: str = "",
    blind_mode: bool = False,
    weights: RubricWeights | None = None,
) -> CandidateEvaluation:
    weights = weights or RubricWeights()
    text_for_llm = mask_pii_for_blind_screening(resume_text) if blind_mode else resume_text

    system_instruction = (
        "You are a strict, evidence-based HR recruiter agent. Evaluate the candidate resume "
        "ONLY against the provided RoleRubric.\n"
        "- Include EVERY skill from must_have_skills (tier='must_have') and nice_to_have_skills (tier='nice_to_have') "
        "in skill_breakdown.\n"
        "- For any skill marked 'matched' or 'partial', evidence_quote MUST be an EXACT, verbatim "
        "substring copied directly from the resume text. Do NOT paraphrase.\n"
        "- If a skill is only listed in a skills header with zero project/work usage, mark it 'partial' "
        "and add a note to red_flags (possible keyword stuffing).\n"
        "- If a skill has no evidence, mark it 'missing' and leave evidence_quote empty.\n"
        "- List any dealbreakers from the rubric that are clearly violated in triggered_dealbreakers.\n"
        "- Do NOT worry about computing overall_score; it will be calculated deterministically in Python.\n"
        "- Draft 3 interview questions probing missing skills, red flags, or vague claims, "
        "plus a personalized outreach_email and a polite rejection_email."
    )
    prompt = (
        f"ROLE RUBRIC:\n{rubric.model_dump_json(indent=2)}\n\n"
        f"RESUME FILE: {'[BLINDED]' if blind_mode else filename}\n"
        f"RESUME TEXT:\n{text_for_llm}"
    )
    evaluation = _call_structured(prompt, CandidateEvaluation, system_instruction)
    evaluation.blind_mode_used = blind_mode

    if blind_mode:
        evaluation.candidate_name = f"Blind Candidate ({filename})"

    return _verify_quotes_and_score(evaluation, text_for_llm, weights, rubric)


def evaluate_batch(
    resumes: list[tuple[str, str]],
    rubric: RoleRubric,
    max_workers: int = 4,
    blind_mode: bool = False,
    weights: RubricWeights | None = None,
) -> list[CandidateEvaluation]:
    """resumes: list of (filename, resume_text). Returns list sorted by overall_score desc."""
    results: list[CandidateEvaluation] = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(evaluate_candidate, text, rubric, name, blind_mode, weights): name
            for name, text in resumes
            if text.strip()
        }
        for future in as_completed(future_map):
            results.append(future.result())

    results.sort(key=lambda c: c.overall_score, reverse=True)
    return results