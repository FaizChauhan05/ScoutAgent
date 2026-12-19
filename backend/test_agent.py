from backend.agent import build_role_package, evaluate_batch

SAMPLE_JD = """
We are hiring a Junior AI Engineer (0-2 years, Remote).
Must have: Python, FastAPI, LLM APIs (Gemini/OpenAI), Pydantic structured outputs.
Nice to have: RAG pipelines, Docker, Next.js.
Dealbreaker: No hands-on deployed projects.
"""

SAMPLE_RESUMES = [
    (
        "alice_strong.txt",
        "Alice Sharma | alice@example.com | +91 9876543210 | 2024\n"
        "Built a production RAG & FastAPI service deployed with Docker on AWS. "
        "Daily Python dev using google-genai SDK and Pydantic schemas for structured JSON extraction.",
    ),
    (
        "charlie_stuffer.txt",
        "Charlie Rao | charlie@example.com | 2025\n"
        "Skills: Python, FastAPI, LLM APIs, Gemini, OpenAI, Pydantic, RAG, Docker, Next.js.\n"
        "Experience: Data entry clerk using Google Sheets for 6 months. No deployed software projects yet.",
    ),
    (
        "bob_weak.txt",
        "Bob Verma | bob@example.com\n"
        "Marketing intern experienced in Canva, Instagram reels, and Excel pivot tables.",
    ),
]

if __name__ == "__main__":
    print("1. Building Role Package...")
    role_pkg = build_role_package(SAMPLE_JD)
    print(f"Role: {role_pkg.rubric.role_title}\n")

    print("2. Screening Batch (Blind Mode = ON)...")
    ranked = evaluate_batch(SAMPLE_RESUMES, role_pkg.rubric, blind_mode=True)
    for c in ranked:
        print(f"=== {c.candidate_name} | Score: {c.overall_score}/100 | {c.verdict} ===")
        print(f"  Summary: {c.one_line_summary}")
        print(f"  Unverified quotes: {c.unverified_quote_count}")
        print(f"  Dealbreakers: {c.triggered_dealbreakers}")
        print(f"  Red flags: {c.red_flags}")
        print(f"  Q1: {c.interview_questions[0] if c.interview_questions else 'None'}\n")