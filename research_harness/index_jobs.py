"""Guest index job transitions. The workspace owns locks, leases and scheduling."""

from dataclasses import dataclass
from time import monotonic

from . import kure


def new_job(*, topic_only, sparse, backfill=False):
    job = dict(state="queued", indexed_pages=0, added_pages=0, last=0,
               _topic_only=topic_only, _sparse=sparse, _queued_at=monotonic())
    if backfill:
        job["_backfill"] = True
    if sparse:
        job.update(profile="kure_e", document_engine=kure.document_engine())
    return job


def switch_job(old, *, off, sparse, retry, submitted, topics):
    """Replace only work affected by the switch. Never restart a cancelled job."""
    state = old.get("state")
    if state == "cancelled" or (retry and state != "failed"):
        return None
    done = state == "completed"
    if off and (done or old.get("_topic_only")):
        return None
    if not off and old and not old.get("_topic_only") and state != "failed":
        return None
    backfill = done or bool(old.get("_backfill"))
    job = new_job(topic_only=off, sparse=sparse, backfill=backfill)
    if off and not submitted and (backfill or not topics):
        job["state"] = "completed"
    return job


def registration_job(old, *, topic_only, sparse, retry, refresh_topics):
    """Resume the same cursor only for the same kind of job."""
    if old and old["state"] in ("failed", "cancelled") and not retry:
        return None
    if old and old["state"] == "completed" and not refresh_topics:
        return None
    if not old or old["_topic_only"] != topic_only or old["_sparse"] != sparse:
        return new_job(topic_only=topic_only, sparse=sparse)
    if old["state"] != "queued":
        old["_queued_at"] = monotonic()
    old["state"] = "queued"
    for key in ("_backfill", "error", "storage_warning"):
        old.pop(key, None)
    return old


@dataclass
class IndexBatch:
    """One quantum. A preview is a hint and never advances the page cursor."""

    text_state: str
    expected_pages: int = 0
    report: dict | None = None
    preview_chunks: int | None = None
    preview_reused: int = 0
    samples: dict | None = None
    pressure: bool | None = None

    @property
    def paused(self):
        return self.text_state in ("cancelled", "failed")

    @property
    def complete(self):
        return self.text_state == "complete"

    def processed(self, job):
        return job["indexed_pages"] + (self.report["indexed"] if self.report else 0)

    def ready_for_topics(self, job):
        return self.complete and not job.get("_backfill") and self.processed(job) == self.expected_pages

    def record(self, job, began, finished, *, cancelled, closing):
        """Commit the completed work and return whether to retain the dense worker lease."""
        elapsed = round((finished - began) * 1000)
        if self.preview_chunks is not None:
            job["_preview_checked"] = True
            job["reused_chunks"] = job.get("reused_chunks", 0) + self.preview_reused
            if self.preview_chunks:
                job["_samples"] = self.samples
            job.update(preview_chunks=self.preview_chunks, preview_ms=elapsed)
        if self.report is not None:
            if self.pressure is not None:
                job["storage_warning"] = self.pressure
            job.setdefault("first_batch_wait_ms", round((began - job["_queued_at"]) * 1000))
            job["processing_ms"] = job.get("processing_ms", 0) + elapsed
            job["indexed_pages"] += self.report["indexed"]
            job["added_pages"] += self.report["added"]
            if job["_sparse"]:
                job["reused_chunks"] = job.get("reused_chunks", 0) + self.report.get("reused_chunks", 0)
            job["last"] = self.report["last"]

        more = job["indexed_pages"] < self.expected_pages and self.report and self.report["indexed"]
        if cancelled:
            job["state"] = "cancelled"
        elif not closing and not self.paused and (self.preview_chunks is not None or more):
            if not job["_sparse"]:
                return True
            job["state"] = "queued"
            job["_preview_checked"] = self.complete
        elif self.complete and job["indexed_pages"] == self.expected_pages:
            job["state"] = "completed"
        else:
            job["state"] = "waiting_for_text"
        return False
