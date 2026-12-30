"""Progress analytics overview (Batch 4, Gap 3).

``GET /api/analytics/overview`` — headline study progress computed
from stored data only (services/analytics.py documents exactly what
the stored data can support, including what it cannot: there is no
review-event log and quiz attempts are not recorded). Optionally
scoped to one workspace with ``?workspace_id=``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..repositories import get_repository
from ..services import analytics
from ..services.auth import current_user_id

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/overview")
def overview(workspace_id: str | None = None,
             user_id: str | None = Depends(current_user_id)):
    repo = get_repository()
    exam_date = None
    if workspace_id:
        ws = repo.get_workspace(workspace_id, owner_id=user_id)
        if not ws:
            raise HTTPException(404, "Workspace not found")
        # Ready-only documents, matching counts(): processing or
        # failed uploads are not study material yet.
        totals = {"workspaces": 1,
                  "documents": len([
                      d for d in repo.list_documents(
                          workspace_id, owner_id=user_id)
                      if d.get("status", "ready") == "ready"]),
                  # Counted in the repository query, not by loading
                  # every chunk (embeddings included) to len() it.
                  "chunks": repo.count_ready_chunks(
                      workspace_id, owner_id=user_id)}
        # The exam countdown belongs to one subject: only the scoped
        # overview carries the workspace's exam date (Runner-up 5).
        exam_date = ws.get("exam_date")
    else:
        # Visible-only totals: global counts would leak other
        # tenants' documents/chunks into an unscoped overview.
        totals = repo.counts(owner_id=user_id)
    return analytics.compute_overview(
        totals, repo.list_flashcards(workspace_id, owner_id=user_id),
        workspace_id=workspace_id, exam_date=exam_date)
