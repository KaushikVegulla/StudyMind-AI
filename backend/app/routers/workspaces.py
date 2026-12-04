from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..repositories import get_repository
from ..services.auth import current_user_id

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = ""


# The user_id dependency is the verified Supabase caller, or None
# when accounts are off / the request is anonymous — in which case
# every call below behaves exactly as it did before accounts existed
# (services/auth.py documents the rules).

@router.get("")
def list_workspaces(user_id: str | None = Depends(current_user_id)):
    return get_repository().list_workspaces(owner_id=user_id)


@router.post("", status_code=201)
def create_workspace(body: WorkspaceIn,
                     user_id: str | None = Depends(current_user_id)):
    return get_repository().create_workspace(body.name, body.description,
                                             owner_id=user_id)


@router.get("/{workspace_id}")
def get_workspace(workspace_id: str,
                  user_id: str | None = Depends(current_user_id)):
    ws = get_repository().get_workspace(workspace_id, owner_id=user_id)
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return ws


@router.delete("/{workspace_id}", status_code=204)
def delete_workspace(workspace_id: str,
                     user_id: str | None = Depends(current_user_id)):
    if not get_repository().delete_workspace(workspace_id,
                                             owner_id=user_id):
        raise HTTPException(404, "Workspace not found")
