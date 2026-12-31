"""Payload ingestion route."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends

from anchorprune.api.dependencies import IdempotencyKey, get_run_service
from anchorprune.api.schemas import AddPayloadRequest, AddPayloadResponse
from anchorprune.services import RunService

router = APIRouter(prefix="/runs", tags=["payload"])


@router.post("/{run_id}/payload", response_model=AddPayloadResponse)
def add_payload(
    run_id: str,
    request: AddPayloadRequest,
    idempotency_key: Optional[str] = IdempotencyKey,
    service: RunService = Depends(get_run_service),
) -> AddPayloadResponse:
    block_id = service.add_payload(
        run_id,
        block_type=request.block_type,
        content=request.content,
        decision_impact=request.decision_impact,
        metadata=request.metadata,
        idempotency_key=idempotency_key,
        expected_version=request.expected_version,
    )
    return AddPayloadResponse(run_id=run_id, payload_block_id=block_id)
