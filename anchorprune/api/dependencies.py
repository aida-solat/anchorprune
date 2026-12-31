"""Dependency injection.

The :class:`RunService` is stored on ``app.state`` by :func:`create_app`, so
tests can spin up an app against a temporary SQLite database (or override the
dependency) without globals.
"""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header, Request

from anchorprune.errors import ReviewNotAuthorizedError
from anchorprune.services import RunService


def get_run_service(request: Request) -> RunService:
    return request.app.state.run_service


# Clients send this to make a retried request return the first response.
IdempotencyKey = Header(None, alias="Idempotency-Key", min_length=1, max_length=200)


def require_review_token(
    request: Request,
    token: Optional[str] = Header(None, alias="X-AnchorPrune-Review-Token"),
) -> None:
    """Admit only callers holding the review token.

    Payload and model output reach the service through the ordinary endpoints, so
    the process that sends them must not be able to approve its own proposals.
    With no token configured, review over HTTP stays off.
    """

    expected = request.app.state.review_token
    if not expected:
        raise ReviewNotAuthorizedError(
            "Review over HTTP is disabled. Set ANCHORPRUNE_REVIEW_TOKEN to enable it."
        )
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise ReviewNotAuthorizedError("The review token is missing or wrong.")
