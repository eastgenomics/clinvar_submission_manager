"""
Database access for clinvar_submission_manager.

All SQL lives here. The rest of the tool works with plain dicts.

Tables (schema `testdirectory`):
    inca               read-only. Never written by this tool.
    clinvar_accession  current state, one row per group (7-column key = one SCV)
    clinvar_events     history, one row per submission attempt (insert-only,
                       except clinvar_status which the status check fills in)

Invariants enforced here (see build-prompt "Invariants"):
    * accession_id / local_id / linking_id are never in the upsert's
      DO UPDATE SET. accession_id is only set by set_accession_id(), and only
      while it is still NULL.
    * clinvar_events is only ever INSERTed; the single UPDATE is
      set_event_status(), which only fills clinvar_status while it is NULL.
    * Nothing writes to testdirectory.inca.
"""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, Engine


logger = logging.getLogger(__name__)

SCHEMA = "testdirectory"

# The 7 columns that identify one group / one ClinVar record (SCV).
KEY_COLUMNS = (
    "chromosome",
    "start",
    "reference_allele",
    "alternate_allele",
    "ref_genome",
    "preferred_condition_name",
    "organisation_id",
)


# -----------------------------------------------------------------------------
# Connection
# -----------------------------------------------------------------------------
def get_engine(db_credentials_path: str | Path, database: str = "ngtd") -> Engine:
    """
    Build a SQLAlchemy engine from the same credentials JSON pandora.py uses:
        {"user": "...", "pwd": "...", "endpoint": "...", "port": "5432"}
    `port` is optional (defaults to 5432).

    URL.create() is used instead of an f-string so passwords containing
    characters such as @ : / are escaped correctly.
    """
    with open(db_credentials_path, encoding="utf8") as f:
        creds = json.load(f)

    url = URL.create(
        drivername="postgresql+psycopg2",
        username=creds["user"],
        password=creds["pwd"],
        host=creds["endpoint"],
        port=int(creds.get("port") or 5432),
        database=database,
        query={"sslmode": "require"},
    )

    return create_engine(url)


# -----------------------------------------------------------------------------
# Helpers
# -----------------------------------------------------------------------------
def generate_local_id() -> str:
    """Same format pandora.py uses for local_id / linking_id."""
    return f"uid_{uuid.uuid1().time}"


def group_key(row: dict[str, Any]) -> tuple:
    """
    Normalised 7-column key for matching inca groups to clinvar_accession rows
    in Python.
    """
    return (
        row["chromosome"],
        int(row["start"]),
        row["reference_allele"],
        row["alternate_allele"],
        row["ref_genome"],
        row["preferred_condition_name"],
        row["organisation_id"],
    )


# -----------------------------------------------------------------------------
# Phase 1: status check of pending submissions
# -----------------------------------------------------------------------------
def get_pending_events(organisation_id: str, engine: Engine) -> list[dict[str, Any]]:
    """
    Events still awaiting a ClinVar outcome for this organisation.

    TO CHECK: Held (--hold_for_review) events have no clinvar_submission_id and are
    excluded - there is nothing to poll ClinVar for. Multiple events (event = one  
    submission attempt for one var) share one SUB id (one batch), so callers should  
    poll once per distinct clinvar_submission_id and match results back via  
    local_id (= ClinVar localID).
    """
    query = text(f"""
        SELECT e.id AS event_id, e.clinvar_submission_id, e.action,
               ca.id AS clinvar_accession_id, ca.local_id, ca.accession_id
        FROM {SCHEMA}.clinvar_events e
        JOIN {SCHEMA}.clinvar_accession ca ON e.clinvar_accession_id = ca.id
        WHERE e.clinvar_status IS NULL
          AND e.clinvar_submission_id IS NOT NULL
          AND ca.organisation_id = :org_id
        ORDER BY e.clinvar_submission_id, e.id
    """)
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(query, {"org_id": str(organisation_id)})]


def set_event_status(conn: Connection, event_id: int, clinvar_status: str) -> bool:
    """
    The ONLY update to clinvar_events: record ClinVar's outcome for an
    attempt. Only fills a NULL status, so a resolved outcome is never
    overwritten. Returns True if a row was updated. 
    
    If no rows were updated rowcount is 0 since no output of UPDATE command
    """
    result = conn.execute(
        text(f"""
            UPDATE {SCHEMA}.clinvar_events
            SET clinvar_status = :status
            WHERE id = :event_id AND clinvar_status IS NULL
        """),
        {"status": clinvar_status, "event_id": event_id},
    )
    return result.rowcount == 1


def set_accession_id(conn: Connection, clinvar_accession_id: int, accession_id: str) -> bool:
    """
    Record the SCV ClinVar assigned to a group's first (novel) submission.
    Only sets it while it is NULL - an existing SCV is never replaced.
    Returns True if a row was updated.
    """
    result = conn.execute(
        text(f"""
            UPDATE {SCHEMA}.clinvar_accession
            SET accession_id = :accession_id, last_updated = now()
            WHERE id = :id AND accession_id IS NULL
        """),
        {"accession_id": accession_id, "id": clinvar_accession_id},
    )
    return result.rowcount == 1
