"""
ClinVar Submission API helpers for clinvar_submission_manager.

Ported from eastgenomics/clinvar_submissions utils/clinvar.py (and the
status-check helper from its utils/utils.py), with these changes:

No database access happens in this module.
"""

import json
import logging
from typing import Any

import requests
from requests.adapters import HTTPAdapter, Retry

logger = logging.getLogger(__name__)

# Status values after which the summary report can be read
RESOLVED_STATUSES = ("processed", "error")

REQUEST_TIMEOUT = 60  # seconds, per HTTP call

# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def create_header(api_key: str) -> dict[str, str]:
    """
    Format header for ClinVar API submission
    Inputs:
        api_key (str): API key for ClinVar
    Outputs:
        header (dict): Header for ClinVar API query
    """
    header = {
        "SP-API-KEY": api_key,
        "Content-type": "application/json"
    }
    return header


def _session(no_retry_option: bool) -> requests.Session:
    """
    Session with the old tool's retry policy (10 retries, 0.5 s backoff).

    urllib3's Retry does not re-send a POST after a read error or an error
    status by default, only on connection failures where nothing was sent, so
    retries cannot create a duplicate submission.
    """
    session = requests.Session()
    if no_retry_option:
        retries = Retry(total=0)
    else:
        retries = Retry(total=10, backoff_factor=0.5)
    session.mount("https://", HTTPAdapter(max_retries=retries))
    return session


def get_submission_status(
    submission_id: str,
    header: dict[str, str],
    api_url: str,
    no_retry_option: bool = False,
) -> tuple[str, dict[str, Any]]:
    """
    Ask ClinVar for a submission's status (port of the old
    utils.submission_status_check).

    Inputs:
        submission_id (str): e.g. "SUB12345678"
        header (dict): from create_header
        api_url (str): the same submissions endpoint used for the POST
    Outputs:
        status (str): e.g. "submitted", "processing", "processed", "error"
        status_response (dict): the summary report JSON if ClinVar has
            produced one (with "submissions", "totalSuccess", "totalErrors"),
            otherwise the raw /actions/ response
    Raises:
        RuntimeError: a non-200 response from either request
    """
    url = f"{api_url.rstrip('/')}/{submission_id}/actions/"

    with _session(no_retry_option) as session:
        response = session.get(url, headers=header, timeout=REQUEST_TIMEOUT)
        if response.status_code != 200:
            raise RuntimeError(
                f"Status check failed for {submission_id} "
                f"(HTTP {response.status_code}): {response.text}"
            )
        status_response = response.json()

        action = status_response["actions"][0]
        status = action["status"]
        logger.info("Submission %s has status %s", submission_id, status)

        responses = action.get("responses") or []
        if not responses:
            logger.info("No responses yet for %s; check back later", submission_id)
            return status, status_response

        try:
            file_url = responses[0]["files"][0]["url"]
        except (KeyError, IndexError):
            logger.warning(
                "Submission %s has responses but no summary file URL: %s",
                submission_id,
                responses,
            )
            return status, status_response

        file_response = session.get(file_url, headers=header, timeout=REQUEST_TIMEOUT)
        if file_response.status_code != 200:
            raise RuntimeError(
                f"Summary report fetch failed for {submission_id} "
                f"(HTTP {file_response.status_code}): {file_response.text}"
            )
        return status, file_response.json()


def process_submission_status(
    status: str, response: dict[str, Any]
) -> tuple[dict[str, str], dict[str, str]]:
    """
    Split a summary report into successes and failures, keyed by localID.

    Inputs:
        status (str): overall submission status
        response (dict): summary report from get_submission_status
    Outputs:
        accession_ids (dict): localID -> SCV for items that succeeded
        errors (dict): localID -> joined error messages for items that failed
        Both are empty while the submission is unresolved.

    "error" can be a partial success: some items accepted, some rejected, so
    both dicts may be populated.
    """
    accession_ids: dict[str, str] = {}
    errors: dict[str, str] = {}

    if status not in RESOLVED_STATUSES:
        logger.info("Batch status %s; not yet processed by ClinVar", status)
        return accession_ids, errors

    submissions = response.get("submissions")
    if submissions is None:
        logger.warning(
            "Status %s but no summary report available yet; will retry next run",
            status,
        )
        return accession_ids, errors

    logger.info(
        "%s item(s) succeeded, %s failed",
        response.get("totalSuccess"),
        response.get("totalErrors"),
    )
    for submission in submissions:
        identifiers = submission.get("identifiers", {})
        local_id = identifiers.get("localID")
        if not local_id:
            # Can't be matched back to a clinvar_events row, so skip it rather
            # than storing it under a None key. Log it in full so it's not lost.
            logger.warning(
                "Summary report item has no localID; cannot match it to an "
                "event, skipping: %s",
                submission,
            )
            continue
        if submission.get("errors"):
            messages = [
                err_msg["userMessage"]
                for error in submission["errors"]
                for err_msg in error.get("output", {}).get("errors", [])
            ]
            errors[local_id] = ", ".join(messages)
        else:
            accession_ids[local_id] = identifiers.get("clinvarAccession")

    return accession_ids, errors
