"""Study HTTP routes."""

from uuid import UUID

from asyncer import asyncify
from fastapi import APIRouter, HTTPException, status

from src.exceptions import NotFoundError
from src.schemas import NOT_AUTHENTICATED_RESPONSE, error_responses
from src.studies import service as study_service
from src.studies.dependencies import CurrentUserDep
from src.studies.schemas import StudyDetailResponse, StudyResponse

router = APIRouter(prefix="/studies", tags=["studies"], responses=NOT_AUTHENTICATED_RESPONSE)


@router.get("", summary="Active studies")
async def list_studies(user: CurrentUserDep) -> list[StudyResponse]:
    del user
    studies = await asyncify(study_service.list_active_studies)()
    return [
        StudyResponse(
            id=study.id,
            section=study.section,
            title=study.title,
            client_name=study.client_name,
            status=study.status,
        )
        for study in studies
    ]


@router.get(
    "/{study_id}",
    summary="Current case study details",
    responses=error_responses(
        HTTP_404_NOT_FOUND=("Study not found", "Study not found"),
    ),
)
async def get_study(study_id: UUID, user: CurrentUserDep) -> StudyDetailResponse:
    del user
    try:
        row = await asyncify(study_service.get_active_study)(study_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Study not found",
        ) from exc
    return StudyDetailResponse(**row)
