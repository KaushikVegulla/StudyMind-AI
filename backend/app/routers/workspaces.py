from __future__ import annotations

import re
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from ..repositories import get_repository
from ..services.auth import current_user_id

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        # Whitespace-only names are empty names.
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class WorkspacePatch(BaseModel):
    """Partial workspace update (Batch 4 Runner-up 5). Only the
    fields present in the request are changed; ``exam_date: null``
    clears the date, which is how the light planner turns off."""
    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    exam_date: str | None = None

    @model_validator(mode="after")
    def _reject_explicit_nulls(self):
        # Only exam_date may be nulled (that clears it). An
        # explicit {"name": null} used to reach the database as a
        # NOT NULL violation (500) on Postgres and a stored null
        # that crashed later uploads on the memory backend; it is
        # a 422 here, identically on both.
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name must not be null")
        if "description" in self.model_fields_set \
                and self.description is None:
            raise ValueError("description must not be null")
        return self

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("exam_date")
    @classmethod
    def _check_exam_date(cls, value: str | None) -> str | None:
        """Validate strictly: exactly YYYY-MM-DD and a real calendar
        date (2026-02-30 is a 422, not a silent roll-over). Returns
        the string unchanged — the stored value is the plain date,
        with no time or timezone attached."""
        if value is None:
            return None
        if not _DATE_RE.match(value):
            raise ValueError("exam_date must be YYYY-MM-DD")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise ValueError(
                "exam_date is not a real calendar date") from None
        return value


# The user_id dependency is the verified Supabase caller, or None
# when accounts are off / the request is anonymous — in which case
# no workspaces are visible and writes are refused
# (services/auth.py documents the rules).

@router.get("")
def list_workspaces(user_id: str | None = Depends(current_user_id)):
    return get_repository().list_workspaces(owner_id=user_id)


@router.post("", status_code=201)
def create_workspace(body: WorkspaceIn,
                     user_id: str | None = Depends(current_user_id)):
    # Subjects belong to a signed-in user. Anonymous creation is
    # refused whether accounts are enabled or not: with no
    # verified user there is nobody to own the workspace, and an
    # unowned workspace would be invisible to everyone anyway.
    if user_id is None:
        raise HTTPException(401, "Sign in to create a subject")
    return get_repository().create_workspace(body.name, body.description,
                                             owner_id=user_id)


@router.get("/{workspace_id}")
def get_workspace(workspace_id: str,
                  user_id: str | None = Depends(current_user_id)):
    ws = get_repository().get_workspace(workspace_id, owner_id=user_id)
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return ws


@router.patch("/{workspace_id}")
def update_workspace(workspace_id: str, body: WorkspacePatch,
                     user_id: str | None = Depends(current_user_id)):
    ws = get_repository().update_workspace(
        workspace_id, body.model_dump(exclude_unset=True),
        owner_id=user_id)
    if not ws:
        raise HTTPException(404, "Workspace not found")
    return ws


@router.delete("/{workspace_id}", status_code=204)
def delete_workspace(workspace_id: str,
                     user_id: str | None = Depends(current_user_id)):
    if not get_repository().delete_workspace(workspace_id,
                                             owner_id=user_id):
        raise HTTPException(404, "Workspace not found")
