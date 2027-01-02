"""Private, credential-scoped operation receipts; no automatic mutation retries."""

import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .artifact_io import read_artifact_bytes
from .billing import receipt_billing
from .errors import APIError, UnsubmittedCancellation
from .fingerprints import fingerprint, matches
from .validation import identifier

REJECTED_UPLOAD_ACTIONS = {
    "pose_input": (
        "Retry unchanged inputs with the same request ID. "
        "Use a new request ID if you change the image, motion name, or character."
    ),
    "character_file": "Choose a smaller file and use a new request ID.",
    "upload_policy_unavailable": (
        "Retry the original file later with the same request ID, or use a new request ID for a smaller file."
    ),
}


class Store:
    def __init__(self, directory: Path, scope: str):
        self.directory = Path(directory).expanduser().resolve() / scope
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        self.path = self.directory / "requests.sqlite"
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS requests (
                id TEXT PRIMARY KEY, operation TEXT NOT NULL, fingerprint TEXT NOT NULL,
                state TEXT NOT NULL, result TEXT, updated REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, metadata TEXT NOT NULL)""")
            if "error" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN error TEXT")
            if "progress" not in {row[1] for row in db.execute("PRAGMA table_info(requests)")}:
                db.execute("ALTER TABLE requests ADD COLUMN progress TEXT")
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def get_request(self, request_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT operation,state,result,updated,error,progress FROM requests WHERE id=?",
                (identifier(request_id),),
            ).fetchone()
        if row is None:
            return {"request_id": request_id, "state": "not_found"}
        error = json.loads(row[4]) if row[4] else None
        return {
            "request_id": request_id,
            "operation": row[0],
            "state": row[1],
            "result": json.loads(row[2]) if row[2] else None,
            "updated_at_unix": row[3],
            "error": error,
            **({"progress": json.loads(row[5])} if row[5] else {}),
            "next_action": (
                REJECTED_UPLOAD_ACTIONS.get(
                    (error or {}).get("category"),
                    "Correct the reported cause, then explicitly retry the same request ID and arguments",
                )
                if row[1] == "rejected"
                else ("Inspect the configured Uthana account; do not resubmit" if row[1] != "complete" else None)
            ),
        }

    def record_progress(self, request_id, operation, progress):
        """Persist confirmed intermediate IDs before the next upstream write."""
        encoded = json.dumps(progress, allow_nan=False)
        if len(encoded.encode()) > 8192:
            raise ValueError("Intermediate operation progress is too large")
        with self.connect() as db:
            cursor = db.execute(
                "UPDATE requests SET progress=?,updated=? WHERE id=? AND operation=? AND state='pending'",
                (encoded, time.time(), identifier(request_id), operation),
            )
            if cursor.rowcount != 1:
                raise ValueError("Progress requires an active matching request")

    @staticmethod
    def fingerprint(operation, args):
        return fingerprint(operation, args)

    def completed(self, request_id, operation):
        """Inspect local state before dependencies; this alone does not validate changed caller arguments."""
        status = self.get_request(request_id)
        if status["state"] == "not_found":
            return None
        if status["operation"] != operation:
            raise ValueError("request_id was already used with different arguments")
        if status["state"] == "complete":
            return status["result"]
        if status["state"] == "rejected":
            return None
        raise ValueError(
            "Request is pending or unresolved. Inspect get_request_status and the configured Uthana account; do not resubmit"
        )

    def replay(self, request_id, operation, args):
        with self.connect() as db:
            row = db.execute(
                "SELECT fingerprint,state,result FROM requests WHERE id=?", (identifier(request_id),)
            ).fetchone()
        if row is None or not matches(row[0], operation, args):
            raise ValueError("request_id was already used with different arguments")
        if row[1] != "complete":
            raise ValueError(
                "Request is pending or unresolved. Inspect get_request_status and the configured Uthana account; do not resubmit"
            )
        return {**json.loads(row[2]), "replayed": True}

    def _claim_preview_finalization(self, db, *, preview_request_id, finalizing_request_id):
        """Bind a preview in the same transaction that claims its finalizing request."""
        row = db.execute("SELECT operation,state,result FROM requests WHERE id=?", (preview_request_id,)).fetchone()
        if row is None or row[0] != "character_prompt_preview" or row[1] != "complete":
            raise ValueError("preview_request_id must name a completed preview_character_from_prompt request")
        result = json.loads(row[2])
        claimed_by = result.get("finalized_by")
        if claimed_by and claimed_by != finalizing_request_id:
            raise ValueError(
                "This character preview is already finalized by a different request_id; "
                "generate a new preview to create another character"
            )
        if claimed_by != finalizing_request_id:
            result["finalized_by"] = finalizing_request_id
            db.execute(
                "UPDATE requests SET result=? WHERE id=?",
                (json.dumps(result, allow_nan=False), preview_request_id),
            )

    def record_verification(self, request_id, observation):
        """Retain native verification evidence without rewriting the confirmed operation."""
        identifier(request_id)
        if observation.get("status") not in {"unverified", "failed", "verified_metadata"}:
            raise ValueError("Invalid saved-motion verification status")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT operation,state,result FROM requests WHERE id=?", (request_id,)).fetchone()
            if row is None or row[0] not in {"trim", "save", "loop", "stitch", "mirror"} or row[1] != "complete":
                raise ValueError("Verification requires a completed native-edit receipt")
            result = json.loads(row[2])
            previous = result.get("previous_verification")
            # An unavailable metadata read cannot overturn a conclusive earlier finding.
            if observation["status"] != "unverified" or not previous or previous["status"] == "unverified":
                previous = observation
            history = {"previous_verification": previous, "last_verification_attempt": observation}
            result.update(history)
            db.execute(
                "UPDATE requests SET result=? WHERE id=?",
                (json.dumps(result, allow_nan=False), request_id),
            )
        return history

    async def mutation(self, request_id, operation, args, invoke, *, expected_rejected_at=...):
        identifier(request_id)
        fingerprint = self.fingerprint(operation, args)
        with self.connect() as db:
            # Claim atomically across local processes before making any upstream mutation.
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT fingerprint,state,result,updated FROM requests WHERE id=?", (request_id,)
            ).fetchone()
            if row:
                if not matches(row[0], operation, args):
                    raise ValueError("request_id was already used with different arguments")
                if row[1] == "complete":
                    return {**json.loads(row[2]), "replayed": True}
                if row[1] != "rejected":
                    raise ValueError(
                        "Request is pending or unresolved. Inspect get_request_status and the configured Uthana account; do not resubmit"
                    )
                if expected_rejected_at is not ... and expected_rejected_at != row[3]:
                    raise ValueError(
                        "The request was rejected while this call was in progress. Inspect get_request_status before retrying."
                    )
            if operation == "character_from_prompt":
                self._claim_preview_finalization(
                    db, preview_request_id=args["preview_request_id"], finalizing_request_id=request_id
                )
            if row:
                db.execute(
                    "UPDATE requests SET state='pending',result=NULL,error=NULL,updated=? WHERE id=?",
                    (time.time(), request_id),
                )
            else:
                db.execute(
                    "INSERT INTO requests (id,operation,fingerprint,state,result,updated) VALUES (?,?,?,'pending',NULL,?)",
                    (request_id, operation, fingerprint, time.time()),
                )
        try:
            result = await invoke()
            billing = receipt_billing(operation, args)
            result = {
                **result,
                "request_id": request_id,
                "billing": billing,
                "credits_used": 0 if billing["cost_status"] == "free_by_policy" else None,
                "usage_status": "free_by_policy" if billing["cost_status"] == "free_by_policy" else "unknown",
            }
            encoded = json.dumps(result, allow_nan=False)
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, APIError):
                error = exc
            elif isinstance(exc, UnsubmittedCancellation):
                error = APIError(str(exc), category="interrupted", outcome="rejected")
            else:
                error = APIError(
                    (
                        "Submission was interrupted; upstream work may continue."
                        if isinstance(exc, asyncio.CancelledError)
                        else "Operation outcome is unconfirmed. Inspect the configured Uthana account before any further submission"
                    ),
                    category="interrupted" if isinstance(exc, asyncio.CancelledError) else "unconfirmed",
                )
            state = "rejected" if error.outcome == "rejected" else "unknown"
            logging.getLogger(__name__).warning(
                "mutation_outcome tenant=%s request_id=%s operation=%s state=%s category=%s",
                self.directory.name,
                request_id,
                operation,
                state,
                error.category,
            )
            with self.connect() as db:
                db.execute(
                    "UPDATE requests SET state=?,error=?,updated=? WHERE id=?",
                    (state, json.dumps(error.details()), time.time(), request_id),
                )
            if isinstance(exc, asyncio.CancelledError):
                raise
            if state == "rejected":
                guidance = REJECTED_UPLOAD_ACTIONS.get(
                    error.category,
                    (
                        "Use a new request ID when changing the clip range."
                        if error.category in {"video_length", "video_trim"}
                        else "Correct the cause, then explicitly retry the same request ID and arguments."
                    ),
                )
                raise APIError(
                    f"{error} {guidance}",
                    category=error.category,
                    outcome="rejected",
                    http_status=error.http_status,
                ) from None
            raise RuntimeError(f"{error} Use get_request_status; do not resubmit an unconfirmed operation.") from None
        with self.connect() as db:
            db.execute(
                "UPDATE requests SET state='complete',result=?,updated=? WHERE id=?", (encoded, time.time(), request_id)
            )
        return {**result, "replayed": False}

    def artifact(self, data: bytes, suffix: str, metadata: dict):
        artifact_id = uuid.uuid4().hex
        filename = artifact_id + suffix
        path = self.directory / filename
        # Exclusive creation and private permissions, independent of the caller's umask.
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(data)
        record = {
            **metadata,
            "artifact_id": artifact_id,
            "local_path": str(path),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        }
        with self.connect() as db:
            db.execute("INSERT INTO artifacts VALUES (?,?,?)", (artifact_id, filename, json.dumps(record)))
        return record

    def read_artifact(self, artifact_id):
        with self.connect() as db:
            row = db.execute(
                "SELECT filename,metadata FROM artifacts WHERE id=?", (identifier(artifact_id),)
            ).fetchone()
        if not row:
            raise ValueError("Artifact not found in this credential's local state")
        path = self.directory / row[0]
        metadata = json.loads(row[1])
        data = read_artifact_bytes(path, metadata)
        return data, metadata
