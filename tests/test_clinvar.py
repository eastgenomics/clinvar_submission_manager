"""
Unit tests for utils/clinvar.py, one TestCase per function.

Written in the same style as eastgenomics/clinvar_submissions
tests/test_clinvar.py: example data at class level, full expected payload
dicts compared with assertEqual, and requests.Session mocked for HTTP.

Run with either:
    python -m unittest discover -s tests_unittest -t .
    pytest tests_unittest
"""

import json
import unittest
import unittest.mock as mock
from copy import deepcopy

import utils.clinvar as clinvar

class TestClinvarBase(unittest.TestCase):
    """Example data shared by the test classes."""

    ref_genomes = ["GRCh37.p13", "GRCh38.p13"]
    api_url = "https://clinvar-api.fake-url.com/api/v1/submissions/"
    org_url = "https://submit.ncbi.nlm.nih.gov/api/2.0/files/fake/acgs.pdf"
    api_key = "SUPER-SECRET-KEY-123"

    # One row from select_submission_groups, plus the ids from ids_for_group
    group_row = {
        "local_id": "uid_123456789",
        "linking_id": "uid_123456789",
        "chromosome": 7,
        "start": 117232266,
        "reference_allele": "C",
        "alternate_allele": "CA",
        "ref_genome": "GRCh37.p13",
        "preferred_condition_name": "Cystic fibrosis",
        "organisation_id": "288359",
        "number_of_individuals": 3,
        "distinct_classifications": 1,
        "inca_id": 205,
        "germline_classification": "Pathogenic",
        "comment_on_classification": "PVS1,PM3_Strong",
        "date_last_evaluated": "2024-10-10",
        "affected_status": "yes",
        "collection_method": "clinical testing",
        "gene_symbol": "CFTR",
        "condition_id_type": None,
        "condition_id_value": None,
    }


    submission_response = {
        "batchProcessingStatus": "Partial success",
        "totalCount": 2,
        "totalErrors": 1,
        "totalSuccess": 1,
        "submissions": [
            {
                "identifiers": {"localID": "uid_12345"},
                "errors": [
                    {"output": {"errors": [
                        {"userMessage": "The identifier cannot be validated"}
                    ]}}
                ],
            },
            {
                "identifiers": {
                    "localID": "uid_67890",
                    "clinvarAccession": "SCV000067890",
                }
            },
        ],
    }


def mock_response(status_code=200, payload=None, text=None):
    response = mock.MagicMock()
    response.status_code = status_code
    response.json.return_value = payload if payload is not None else {}
    response.text = text if text is not None else json.dumps(payload or {})
    return response


def mock_session_class(mock_session_cls):
    """
    Make `with clinvar._session(...) as s` yield the mocked Session instance
    (MagicMock's __enter__ would otherwise return a different mock).
    """
    session = mock_session_cls.return_value
    session.__enter__.return_value = session
    return session


# =========================================================================== #
# HTTP
# =========================================================================== #
class TestCreateHeader(TestClinvarBase):
    def test_create_header(self):
        self.assertEqual(
            clinvar.create_header("foobar"),
            {"SP-API-KEY": "foobar", "Content-type": "application/json"},
        )

class TestSession(TestClinvarBase):
    def test_retries_enabled_by_default(self):
        retries = clinvar._session(False).get_adapter("https://x").max_retries
        self.assertEqual(retries.total, 10)
        self.assertEqual(retries.backoff_factor, 0.5)

    def test_no_retry_option_disables_retries(self):
        retries = clinvar._session(True).get_adapter("https://x").max_retries
        self.assertEqual(retries.total, 0)

    def test_post_not_retried_once_it_may_have_been_sent(self):
        """Prevents a retry from creating a duplicate ClinVar submission."""
        retries = clinvar._session(False).get_adapter("https://x").max_retries
        self.assertNotIn("POST", retries.allowed_methods)

class TestGetSubmissionStatus(TestClinvarBase):
    actions_no_responses = {
        "actions": [{"id": "SUB12345-1", "status": "processing", "responses": []}]
    }
    actions_with_file = {
        "actions": [{
            "id": "SUB12345-1",
            "status": "error",
            "responses": [{
                "status": "error",
                "files": [{"url": "https://dsubmit.ncbi.nlm.nih.gov/x/sub12345-summary-report.json"}],
            }],
        }]
    }

    @mock.patch("utils.clinvar.requests.Session")
    def test_status_url_built_from_api_url(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        session.get.return_value = mock_response(200, self.actions_no_responses)
        for base in (self.api_url, self.api_url.rstrip("/")):
            with self.subTest(api_url=base):
                clinvar.get_submission_status("SUB12345", {}, base)
                self.assertEqual(
                    session.get.call_args[0][0], f"{self.api_url}SUB12345/actions/"
                )

    @mock.patch("utils.clinvar.requests.Session")
    def test_no_responses_yet_returns_actions_response(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        session.get.return_value = mock_response(200, self.actions_no_responses)

        status, response = clinvar.get_submission_status("SUB12345", {}, self.api_url)

        self.assertEqual(status, "processing")
        self.assertEqual(response, self.actions_no_responses)
        session.get.assert_called_once()

    @mock.patch("utils.clinvar.requests.Session")
    def test_summary_report_fetched_when_available(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        session.get.side_effect = [
            mock_response(200, self.actions_with_file),
            mock_response(200, self.submission_response),
        ]
        headers = clinvar.create_header("foobar")

        status, response = clinvar.get_submission_status("SUB12345", headers, self.api_url)

        with self.subTest("returns status and summary report"):
            self.assertEqual(status, "error")
            self.assertEqual(response, self.submission_response)

        with self.subTest("summary report fetched from the file URL with headers"):
            file_call = session.get.call_args_list[1]
            self.assertTrue(file_call[0][0].endswith("sub12345-summary-report.json"))
            self.assertEqual(file_call[1]["headers"], headers)

    @mock.patch("utils.clinvar.requests.Session")
    def test_responses_without_file_url_returns_actions_response(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        actions = {"actions": [{"status": "error", "responses": [{"status": "error"}]}]}
        session.get.return_value = mock_response(200, actions)

        with self.assertLogs("utils.clinvar", level="WARNING"):
            result = clinvar.get_submission_status("SUB12345", {}, self.api_url)

        self.assertEqual(result, ("error", actions))

    @mock.patch("utils.clinvar.requests.Session")
    def test_error_if_status_request_fails(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        session.get.return_value = mock_response(404, text="not found")
        with self.assertRaisesRegex(RuntimeError, "Status check failed"):
            clinvar.get_submission_status("SUB12345", {}, self.api_url)

    @mock.patch("utils.clinvar.requests.Session")
    def test_error_if_summary_report_request_fails(self, mock_session_cls):
        session = mock_session_class(mock_session_cls)
        session.get.side_effect = [
            mock_response(200, self.actions_with_file),
            mock_response(500, text="server error"),
        ]
        with self.assertRaisesRegex(RuntimeError, "Summary report fetch failed"):
            clinvar.get_submission_status("SUB12345", {}, self.api_url)


class TestProcessSubmissionStatus(TestClinvarBase):
    def test_process_submission_status_with_one_error_message(self):
        self.assertEqual(
            clinvar.process_submission_status("error", self.submission_response),
            (
                {"uid_67890": "SCV000067890"},
                {"uid_12345": "The identifier cannot be validated"},
            ),
        )

    def test_process_submission_status_with_two_error_messages(self):
        response = deepcopy(self.submission_response)
        response["submissions"][0]["errors"][0]["output"]["errors"].append(
            {"userMessage": "Matching record already exists."}
        )
        self.assertEqual(
            clinvar.process_submission_status("error", response),
            (
                {"uid_67890": "SCV000067890"},
                {"uid_12345": "The identifier cannot be validated, Matching record"
                              " already exists."},
            ),
        )

    def test_process_submission_status_if_all_successful(self):
        response = deepcopy(self.submission_response)
        response["submissions"][0] = {
            "identifiers": {"localID": "uid_12345", "clinvarAccession": "SCV000012345"}
        }
        self.assertEqual(
            clinvar.process_submission_status("processed", response),
            ({"uid_67890": "SCV000067890", "uid_12345": "SCV000012345"}, {}),
        )

    def test_unprocessed_submission_returns_empty_dicts(self):
        for status in ("submitted", "processing"):
            with self.subTest(status=status):
                self.assertEqual(
                    clinvar.process_submission_status(status, self.submission_response),
                    ({}, {}),
                )

    def test_processed_but_no_summary_report_yet_returns_empty_dicts(self):
        response = {"actions": [{"status": "processed", "responses": []}]}
        with self.assertLogs("utils.clinvar", level="WARNING"):
            result = clinvar.process_submission_status("processed", response)
        self.assertEqual(result, ({}, {}))
