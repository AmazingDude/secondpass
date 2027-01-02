"""Lightweight FastAPI backend: submit → poll job → fetch reviews / outcomes.

No auth. Execution is in-process; job lifecycle and worker results live in
SQLite. Abandoned jobs are interrupted on lookup, never automatically resumed.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.jobs import JobSubmissionError, job_store
from app.multifile import select_python_files
from app.persistence import (
    DEFAULT_DB_PATH,
    InvalidHistoryWindowError,
    JobPage,
    LegacyRunDetail,
    LegacyRunPage,
    get_review,
    get_run,
    list_audit_events,
    list_outcomes_for_file,
    list_reviews,
    list_runs,
)
from app.verified import record_finding_decision

try:
    API_VERSION = version("secondpass")
except PackageNotFoundError:
    API_VERSION = "0.2.0"  # Running from an uninstalled source checkout.

app = FastAPI(
    title="secondpass",
    description=(
        "Personal review API. Submit a path for async Security+Architecture "
        "review, poll job status, fetch persisted reviews, record verified outcomes."
    ),
    version=API_VERSION,
)

# Browser dashboard (Vite default); no auth — local-dev origins only.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ReviewSubmit(BaseModel):
    path: str = Field(..., min_length=1, description="File or directory to review.")
    memory_enabled: bool = Field(True, description="Use saved lesson memory during review.")
    workers: int = Field(2, ge=1, le=16, description="Concurrent file reviews for directories.")
    max_files: int = Field(10, ge=1, le=200, description="Maximum eligible files for directories.")
    include_init: bool = False
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)


class JobAccepted(BaseModel):
    job_id: str


class OutcomeSubmit(BaseModel):
    review_id: int
    index: int = Field(0, ge=0, description="0-based finding index in the review.")
    accepted: bool
    reason: str = Field(..., min_length=1)
    linked_fix_commit: str | None = None


def _serialize_review(stored: Any) -> dict[str, Any]:
    return {
        "id": stored.id,
        "file_path": stored.file_path,
        "worker_name": stored.worker_name,
        "created_at": stored.created_at.isoformat(),
        "gate_threshold": stored.gate_threshold,
        "accepted_count": stored.accepted_count,
        "needs_review_count": stored.needs_review_count,
        "job_id": stored.job_id,
        "review_result": stored.review_result.model_dump(mode="json"),
        "gate_result": stored.gate_result.model_dump(mode="json"),
    }


def _serialize_outcome(stored: Any, memory_promotion: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {
        "id": stored.id,
        "file_path": stored.file_path,
        "accepted": stored.accepted,
        "reason": stored.reason,
        "linked_fix_commit": stored.linked_fix_commit,
        "review_id": stored.review_id,
        "created_at": stored.created_at.isoformat(),
        "finding": stored.finding.model_dump(mode="json"),
    }
    if memory_promotion is not None:
        payload["memory_promotion"] = memory_promotion
    return payload


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.exception_handler(JobSubmissionError)
def job_submission_error_handler(_request: Request, exc: JobSubmissionError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.get("/v1/jobs", response_model=JobPage)
def list_durable_jobs(
    limit: int = Query(50, ge=1, le=100),
    snapshot_sequence: int | None = Query(None, ge=0, le=2**63 - 1),
    before_sequence: int | None = Query(None, ge=1, le=2**63 - 1),
) -> JobPage:
    """Discover durable requests; status is live, page membership is fixed."""
    return job_store.list(
        limit=limit, snapshot_sequence=snapshot_sequence, before_sequence=before_sequence,
    )


@app.get("/v1/runs", response_model=LegacyRunPage)
def list_legacy_runs(
    limit: int = Query(50, ge=1, le=100),
    snapshot_review_id: int | None = Query(None, ge=0, le=2**63 - 1),
    before_review_id: int | None = Query(None, ge=1, le=2**63 - 1),
) -> LegacyRunPage:
    """Discover saved review groups; legacy execution/coverage are unknown."""
    return list_runs(
        limit=limit, snapshot_review_id=snapshot_review_id,
        before_review_id=before_review_id, db_path=DEFAULT_DB_PATH,
    )


@app.exception_handler(InvalidHistoryWindowError)
def invalid_history_window_handler(
    _request: Request, exc: InvalidHistoryWindowError,
) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.get("/v1/runs/{job_id:path}", response_model=LegacyRunDetail)
def get_legacy_run(
    job_id: str, limit: int = Query(50, ge=1, le=100),
    snapshot_review_id: int | None = Query(None, ge=0, le=2**63 - 1),
    before_review_id: int | None = Query(None, ge=1, le=2**63 - 1),
) -> LegacyRunDetail:
    """Read recorded worker results, not a reconstructed live-job report."""
    detail = get_run(
        job_id, limit=limit, snapshot_review_id=snapshot_review_id,
        before_review_id=before_review_id, db_path=DEFAULT_DB_PATH,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="No saved reviews for this job_id")
    return detail


@app.post("/reviews", status_code=202, response_model=JobAccepted)
def submit_review(body: ReviewSubmit) -> JobAccepted:
    """Enqueue one file or a bounded directory review; returns immediately."""
    target = Path(body.path).expanduser()
    if not target.exists():
        raise HTTPException(status_code=400, detail=f"Path does not exist: {body.path}")
    job = job_store.submit(
        str(target.resolve()),
        memory_enabled=body.memory_enabled,
        workers=body.workers,
        max_files=body.max_files,
        include_init=body.include_init,
        include=tuple(body.include),
        exclude=tuple(body.exclude),
    )
    return JobAccepted(job_id=job.job_id)


@app.get("/reviews/preview")
def preview_review(
    path: str = Query(..., min_length=1),
    max_files: int = Query(10, ge=1, le=200),
    include_init: bool = False,
    include: list[str] = Query(default=[]),
    exclude: list[str] = Query(default=[]),
) -> dict[str, Any]:
    """Preview the exact deterministic file selection used by directory jobs."""
    target = Path(path).expanduser()
    if not target.exists():
        raise HTTPException(status_code=400, detail=f"Path does not exist: {path}")
    resolved = target.resolve()
    if resolved.is_file():
        return {
            "path": str(resolved),
            "kind": "file",
            "selected_count": 1,
            "eligible_count": 1,
            "discovered_count": 1,
            "capped": False,
            "files": [resolved.name],
        }
    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail=f"Unsupported path type: {path}")

    selection = select_python_files(
        resolved,
        max_files=max_files,
        include_init=include_init,
        include=include,
        exclude=exclude,
    )
    return {
        "path": str(selection.root),
        "kind": "directory",
        "selected_count": selection.selected_count,
        "eligible_count": selection.eligible_count,
        "discovered_count": selection.discovered_count,
        "capped": selection.capped,
        "files": selection.relative_selected(),
        "skipped": {
            "init": selection.skipped_init_count,
            "trivial": selection.skipped_trivial_count,
            "include": selection.skipped_include_count,
            "exclude": selection.skipped_exclude_count,
            "junk_directories": selection.junk_dirs_pruned,
        },
    }


@app.get("/reviews/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Unknown job_id: {job_id}")
    return job.to_dict()


@app.get("/reviews/jobs/{job_id}/audit")
def get_job_audit(job_id: str) -> dict[str, Any]:
    """Return one ordered audit trail for a submission (both workers).

    Reads SQLite — works after process restart even when the in-memory job
    is gone. 404 only when no events exist for this job_id.
    """
    from app.audit import event_kind

    events = list_audit_events(job_id, db_path=DEFAULT_DB_PATH)
    if not events:
        raise HTTPException(
            status_code=404,
            detail=f"No audit trail for job_id={job_id}",
        )
    return {
        "job_id": job_id,
        "event_count": len(events),
        "events": [
            {
                "id": event.id,
                "kind": event_kind(event.stage),
                "stage": event.stage,
                "worker_name": event.worker_name,
                "timestamp": event.timestamp.isoformat(),
                "detail": event.detail,
            }
            for event in events
        ],
    }


@app.get("/reviews/{review_id}")
def get_persisted_review(review_id: int) -> dict[str, Any]:
    stored = get_review(review_id, db_path=DEFAULT_DB_PATH)
    if stored is None:
        raise HTTPException(status_code=404, detail=f"No review with id={review_id}")
    return _serialize_review(stored)


@app.get("/reviews")
def list_persisted_reviews(
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    items = list_reviews(limit=limit, db_path=DEFAULT_DB_PATH)
    return {"reviews": [_serialize_review(item) for item in items]}


@app.get("/outcomes")
def list_outcomes(
    file_path: str = Query(..., min_length=1),
) -> dict[str, Any]:
    outcomes = list_outcomes_for_file(file_path, db_path=DEFAULT_DB_PATH)
    return {
        "file_path": file_path,
        "outcomes": [_serialize_outcome(item) for item in outcomes],
    }


@app.post("/outcomes")
def create_outcome(body: OutcomeSubmit) -> dict[str, Any]:
    try:
        decision = record_finding_decision(
            body.review_id,
            body.index,
            accepted=body.accepted,
            reason=body.reason,
            linked_fix_commit=body.linked_fix_commit,
            db_path=DEFAULT_DB_PATH,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _serialize_outcome(
        decision.outcome,
        memory_promotion=decision.memory_promotion,
    )


def main() -> None:
    import uvicorn

    uvicorn.run("app.api:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
