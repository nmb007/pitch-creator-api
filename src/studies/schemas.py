"""Study request and response schemas."""

from uuid import UUID

from pydantic import BaseModel


class StudyResponse(BaseModel):
    id: UUID
    section: str
    title: str
    client_name: str | None
    status: str


class StudyDetailResponse(BaseModel):
    id: UUID
    section: str
    title: str
    client_name: str | None = None
    background: str = ""
    challenge: str = ""
    approach: str = ""
    solution: str = ""
    outcome: str = ""
    tech_stack: str = ""
    # Only filled when every structured section above is empty.
    raw_text: str = ""
