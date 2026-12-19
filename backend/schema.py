from typing import Literal
from pydantic import BaseModel, Field

class RoleRubric(BaseModel):
    role_title :  str
    must_have_skills : list[str]
    nice_to_have_skills : list[str]
    dealbreakers : list[str]
    experience_level : str

class RubricWeights(BaseModel):
    must_have_weight : float = Field(default = 0.70, description = "weight for must-have skills (0-1)")
    nice_to_have_weight : float = Field(default = 0.30, description = "weight for nice to have skills (0-1)")
    dealbreaker_penalty : int = Field(default = 25, description = "Points deducted per trait/triggerd dealbreaker")
    

class PlatformRecom(BaseModel):
    platform : str
    reason : str

class RolePackage(BaseModel):
    rubric: RoleRubric
    linkedin_post : str
    concise_job_post : str
    recommended_platforms: list[PlatformRecom]

class SkillMatch(BaseModel):
    skill : str
    tier : Literal["must-have", "nice_to_have"]
    status : Literal["matched", "partial", "missing"]
    evidence_quote : str = Field(
        description="Short verbatim quote from the resume, or empty string if missing"
    )
    quote_verified : bool = Field(
        default = False,
        description = "Computed Deterministicaly in Python after LLM response",
    
    )

class CandidateEvaluation(BaseModel):
    candidate_name: str
    candidate_email: str = Field(
        default="",
        description="Candidate email address extracted from resume text, or empty string if not found",
    )
    overall_score: int = Field(default=0, description="Computed deterministically in Python (0-100)")
    verdict: Literal["Strong Interview", "Human Review", "Low Fit"] = "Human Review"
    one_line_summary: str
    past_experience_summary: list[str] = Field(
        default_factory=list,
        description="2-4 concise bullets summarizing past roles, companies, tenure, and key impact",
    )
    skill_breakdown: list[SkillMatch]
    triggered_dealbreakers: list[str] = Field(
        description="Dealbreakers from the rubric that this candidate clearly violates"
    )
    red_flags: list[str] = Field(
        description="E.g., keyword stuffing with no project evidence, vague claims, unexplained gaps"
    )
    key_gaps: list[str]
    interview_questions: list[str] = Field(
        description="3 targeted questions probing missing skills, red flags, or vague claims"
    )
    outreach_email: str = Field(description="Personalized interview invite email for strong/review fits")
    rejection_email: str = Field(description="Polite, constructive rejection draft for low fits")
    unverified_quote_count: int = 0