"""Human review routes. Every route here requires the review token."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends

from anchorprune.api.dependencies import get_run_service, require_review_token
from anchorprune.api.schemas import ReleaseBlockRequest, ReviewAnchorRequest
from anchorprune.services import RunService

router = APIRouter(
    prefix="/runs", tags=["review"], dependencies=[Depends(require_review_token)]
)


@router.post("/{run_id}/anchors/{anchor_id}/review")
def review_anchor(
    run_id: str,
    anchor_id: str,
    request: ReviewAnchorRequest,
    service: RunService = Depends(get_run_service),
) -> Dict[str, Any]:
    return service.review_anchor(
        run_id,
        anchor_id,
        approve=request.approve,
        reviewer=request.reviewer,
        note=request.note,
    )


@router.post("/{run_id}/blocks/{block_id}/release")
def release_block(
    run_id: str,
    block_id: str,
    request: ReleaseBlockRequest,
    service: RunService = Depends(get_run_service),
) -> Dict[str, Any]:
    return service.release_block(
        run_id, block_id, reviewer=request.reviewer, note=request.note
    )
