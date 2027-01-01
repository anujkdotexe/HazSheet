"""The signed-in user's own account settings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status

from .security import current_user_id
from .store import AppStore

router = APIRouter(tags=["account"])


def _account(store: AppStore, user_id: str) -> dict[str, Any]:
    account = store.get_account(user_id)
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return {"user_id": user_id, "role": account["role"]}


@router.get("/api/account")
def get_account_route(request: Request, user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """Return the caller's role."""
    return _account(request.app.state.store, user_id)
