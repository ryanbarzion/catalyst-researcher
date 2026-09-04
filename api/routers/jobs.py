from fastapi import APIRouter, HTTPException

from api.core.jobs import job_store
from api.schemas.jobs import JobOut

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: str) -> JobOut:
    job = job_store.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found. The API may have restarted; run it again.")
    return JobOut.model_validate(job.to_dict())
