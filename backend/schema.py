from typing import Literal
from pydantic import BaseModel, Field

class RoleRubric(BaseModel):
    role_title :  str
    must_have_skills : list[str]
    nice_to_have_skills : list[str]
    dealbreakers : list[str]
    experience_level : str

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
    status : Literal["matched", "partial", "missing"]
    evidence_quote : str = Field(
        description="Short verbatim quote from the resume, or empty string if missing"
    )

class CandidateEvaluation(BaseModel):
    candidate_name : str
    overall_score : int = Field(description = "Score from 0 to 100")
    verdict: Literal["Strong Interview", "Human Review", 'Low Fit']
    one_line_summary : str
    skill_breakdown : list[SkillMatch]
    key_gaps : list[str]
    interview_questions : list[str] = Field(
        description = "3 targeted quesstions probing missing skills or vague claims"
    )
    outreach_email : str