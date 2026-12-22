"""
Unit tests for utils/database_actions.py, one TestCase per function.

Written in the same style as eastgenomics/clinvar_submissions
tests/test_database_actions.py: the SQLAlchemy engine/connection is mocked,
and each test checks the SQL text and parameters passed to execute(), plus
what the function returns, for each scenario.

Run with either:
    python -m unittest discover -s tests_unittest -t .
    pytest tests_unittest
"""

import json
import unittest
import unittest.mock as mock

# from sqlalchemy.exc import IntegrityError # used later

import utils.database_actions as db

CUH = "288359"


def mock_row(mapping):
    """A SQLAlchemy Row stand-in: the module only uses row._mapping."""
    row = mock.MagicMock()
    row._mapping = mapping
    return row


def engine_with_connect(rows):
    """
    Mock engine for read functions, which use `with engine.connect() as conn`.
    Returns (engine, conn); conn.execute() returns `rows`.
    """
    mock_engine = mock.MagicMock()
    mock_conn = mock.MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    mock_conn.execute.return_value = rows
    return mock_engine, mock_conn


def executed_sql_and_params(mock_conn):
    """
    (SQL string, params dict) from the last conn.execute() call.
    Whitespace in the SQL is collapsed to single spaces so that fragment
    checks don't depend on indentation/alignment.
    """
    call_args = mock_conn.execute.call_args
    return " ".join(str(call_args[0][0]).split()), call_args[0][1]


class TestDatabaseActionsBase(unittest.TestCase):
    """Example data shared by the test classes."""

    group = {
        "chromosome": "7",
        "start": 117232266,
        "reference_allele": "C",
        "alternate_allele": "CA",
        "ref_genome": "GRCh38.p13",
        "preferred_condition_name": "Cystic fibrosis",
        "organisation_id": CUH,
        "number_of_individuals": 2,
        "distinct_classifications": 1,
        "inca_id": 205,
        "germline_classification": "Pathogenic",
        "comment_on_classification": "PVS1,PM3_Strong",
        "date_last_evaluated": "2026-06-02",
        "affected_status": "yes",
        "collection_method": "clinical testing",
        "gene_symbol": "CFTR",
        "condition_id_type": None,
        "condition_id_value": None,
    }

    expected_key = (
        "7", 117232266, "C", "CA", "GRCh38.p13", "Cystic fibrosis", CUH
    )

    accession_row = {
        "id": 1,
        "chromosome": "7",
        "start": 117232266,
        "reference_allele": "C",
        "alternate_allele": "CA",
        "ref_genome": "GRCh38.p13",
        "preferred_condition_name": "Cystic fibrosis",
        "organisation_id": CUH,
        "local_id": "uid_111",
        "linking_id": "uid_111",
        "accession_id": "SCV000012345",
        "latest_inca_id": 101,
        "latest_classification": "Likely pathogenic",
        "latest_comment": "PVS1",
        "number_of_individuals": 1,
        "has_pending_event": False,
    }


# =========================================================================== #
# Connection and helpers
# =========================================================================== #
class TestGetEngine(TestDatabaseActionsBase):
    creds = {"user": "readonly_user", "pwd": "p@ss:w/rd", "endpoint": "db.example.com"}

    def call_get_engine(self, creds, **kwargs):
        """Run get_engine with the creds file and create_engine mocked."""
        with mock.patch(
            "builtins.open", mock.mock_open(read_data=json.dumps(creds))
        ), mock.patch("utils.database_actions.create_engine") as mock_create:
            engine = db.get_engine("creds.json", **kwargs)
        return engine, mock_create

    def test_url_built_from_credentials_file(self):
        _, mock_create = self.call_get_engine({**self.creds, "port": "6543"})
        url = mock_create.call_args[0][0]

        with self.subTest("driver, host, port and database"):
            self.assertEqual(url.drivername, "postgresql+psycopg2")
            self.assertEqual(url.host, "db.example.com")
            self.assertEqual(url.port, 6543)
            self.assertEqual(url.database, "ngtd")

        with self.subTest("SSL is required"):
            self.assertEqual(url.query["sslmode"], "require")

    def test_port_defaults_to_5432_if_not_in_credentials(self):
        _, mock_create = self.call_get_engine(self.creds)
        self.assertEqual(mock_create.call_args[0][0].port, 5432)

    def test_database_can_be_overridden(self):
        _, mock_create = self.call_get_engine(self.creds, database="other")
        self.assertEqual(mock_create.call_args[0][0].database, "other")

    def test_password_with_special_characters_is_kept_intact(self):
        _, mock_create = self.call_get_engine(self.creds)
        url = mock_create.call_args[0][0]

        with self.subTest("password and host are not mangled by @ : /"):
            self.assertEqual(url.password, "p@ss:w/rd")
            self.assertEqual(url.host, "db.example.com")

        with self.subTest("password is hidden when the URL is printed"):
            self.assertNotIn("p@ss", str(url))

    def test_returns_engine_from_create_engine(self):
        engine, mock_create = self.call_get_engine(self.creds)
        self.assertIs(engine, mock_create.return_value)

    def test_missing_credential_key_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.call_get_engine({"user": "u", "endpoint": "h"})


class TestGenerateLocalId(TestDatabaseActionsBase):
    @mock.patch("utils.database_actions.uuid.uuid1")
    def test_format_matches_pandora(self, mock_uuid1):
        mock_uuid1.return_value.time = 139012345678901234
        self.assertEqual(db.generate_local_id(), "uid_139012345678901234")

    def test_successive_ids_are_unique(self):
        ids = {db.generate_local_id() for _ in range(50)}
        self.assertEqual(len(ids), 50)


class TestGroupKey(TestDatabaseActionsBase):
    def test_returns_seven_columns_in_order(self):
        self.assertEqual(db.group_key(self.group), self.expected_key)

    def test_start_is_cast_to_int(self):
        self.assertEqual(
            db.group_key({**self.group, "start": "117232266"}), self.expected_key
        )

    def test_extra_columns_are_ignored(self):
        self.assertEqual(db.group_key(self.accession_row), self.expected_key)

    def test_missing_key_column_raises_key_error(self):
        group = dict(self.group)
        del group["ref_genome"]
        with self.assertRaises(KeyError):
            db.group_key(group)


# =========================================================================== #
# Phase 1: get_pending_events, set_event_status, set_accession_id
# =========================================================================== #
class TestGetPendingEvents(TestDatabaseActionsBase):
    pending = [
        {"event_id": 41, "clinvar_submission_id": "SUB123", "action": "novel",
         "clinvar_accession_table_id": 7, "local_id": "uid_111", "accession_id": None},
        {"event_id": 42, "clinvar_submission_id": "SUB123", "action": "update",
         "clinvar_accession_table_id": 9, "local_id": "uid_222", "accession_id": "SCV1"},
    ]

    def test_sql_selects_unresolved_submitted_events(self):
        mock_engine, mock_conn = engine_with_connect([])
        db.get_pending_events(CUH, mock_engine)
        sql, params = executed_sql_and_params(mock_conn)
        
        with self.subTest("joins events to their group"):
            self.assertIn("FROM testdirectory.clinvar_events e", sql)
            self.assertIn(
                "JOIN testdirectory.clinvar_accession ca ON e.clinvar_accession_table_id = ca.id",
                sql,
            )

        with self.subTest("only events awaiting an outcome"):
            self.assertIn("e.clinvar_status IS NULL", sql)

        with self.subTest("held events (no SUB id) are excluded"):
            self.assertIn("e.clinvar_submission_id IS NOT NULL", sql)
        # QUESTION: why just check this field? why not look at the others event_id, e.action, etc
        # Does each one need to be checked?
        with self.subTest("returns local_id for matching ClinVar results"):
            self.assertIn("ca.local_id", sql)

        with self.subTest("ordered by batch"):
            self.assertIn("ORDER BY e.clinvar_submission_id, e.id", sql)

        with self.subTest("parameters"):
            self.assertEqual(params, {"org_id": CUH})

    def test_returns_list_of_dicts(self):
        mock_engine, _ = engine_with_connect([mock_row(r) for r in self.pending])
        self.assertEqual(db.get_pending_events(CUH, mock_engine), self.pending)

    def test_no_pending_events_returns_empty_list(self):
        mock_engine, _ = engine_with_connect([])
        self.assertEqual(db.get_pending_events(CUH, mock_engine), [])


class TestSetEventStatus(TestDatabaseActionsBase):
    def test_sql_only_fills_null_status(self):
        mock_conn = mock.MagicMock()
        db.set_event_status(mock_conn, 41, "processed")
        sql, params = executed_sql_and_params(mock_conn)

        with self.subTest("updates clinvar_events.clinvar_status"):
            self.assertIn("UPDATE testdirectory.clinvar_events", sql)
            self.assertIn("SET clinvar_status = :status", sql)

        with self.subTest("never overwrites a resolved status"):
            self.assertIn("WHERE id = :event_id AND clinvar_status IS NULL", sql)

        with self.subTest("parameters"):
            self.assertEqual(params, {"status": "processed", "event_id": 41})

    def test_returns_true_when_row_updated(self):
        mock_conn = mock.MagicMock()
        mock_conn.execute.return_value.rowcount = 1
        self.assertTrue(db.set_event_status(mock_conn, 41, "processed"))

    def test_returns_false_when_status_already_set(self):
        mock_conn = mock.MagicMock()
        mock_conn.execute.return_value.rowcount = 0
        self.assertFalse(db.set_event_status(mock_conn, 41, "processed"))

    def test_error_message_stored_as_given(self):
        mock_conn = mock.MagicMock()
        db.set_event_status(mock_conn, 43, "error: Invalid condition")
        _, params = executed_sql_and_params(mock_conn)
        self.assertEqual(params["status"], "error: Invalid condition")
    # TODO: in main script, need "with engine.begin() as conn" to commit
    def test_does_not_commit(self):
        """The caller owns the transaction."""
        mock_conn = mock.MagicMock()
        db.set_event_status(mock_conn, 41, "processed")
        mock_conn.commit.assert_not_called()


class TestSetAccessionId(TestDatabaseActionsBase):
    def test_sql_only_fills_null_accession_id(self):
        mock_conn = mock.MagicMock()
        db.set_accession_id(mock_conn, 7, "SCV000012345")
        sql, params = executed_sql_and_params(mock_conn)

        with self.subTest("updates clinvar_accession and bumps last_updated"):
            self.assertIn("UPDATE testdirectory.clinvar_accession", sql)
            self.assertIn("SET accession_id = :accession_id, last_updated = now()", sql)

        with self.subTest("never replaces an existing SCV"):
            self.assertIn("WHERE id = :id AND accession_id IS NULL", sql)

        with self.subTest("parameters"):
            self.assertEqual(params, {"accession_id": "SCV000012345", "id": 7})

    def test_returns_true_when_row_updated(self):
        mock_conn = mock.MagicMock()
        mock_conn.execute.return_value.rowcount = 1
        self.assertTrue(db.set_accession_id(mock_conn, 7, "SCV000012345"))

    def test_returns_false_when_scv_already_set(self):
        mock_conn = mock.MagicMock()
        mock_conn.execute.return_value.rowcount = 0
        self.assertFalse(db.set_accession_id(mock_conn, 7, "SCV000012345"))

    def test_does_not_commit(self):
        """The caller owns the transaction."""
        mock_conn = mock.MagicMock()
        db.set_accession_id(mock_conn, 7, "SCV000012345")
        mock_conn.commit.assert_not_called()
