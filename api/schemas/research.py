from pydantic import BaseModel, Field


class ResearchRequest(BaseModel):
    ticker: str
    catalyst_context: str = ""
    idea_id: int | None = None  # If provided, save report to this idea
    hypothesis: str = ""
    sources: list[str] = Field(default_factory=list)
    theme_title: str = ""
    theme_headlines: list[str] = Field(default_factory=list)


class ResearchResponse(BaseModel):
    report_md: str
