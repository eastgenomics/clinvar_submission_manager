-- =============================================================================
-- Migration 001 (Step A): create clinvar_accession and clinvar_events
-- =============================================================================
--
-- Source:  DESIGN §5 "Data model", clinvar_submission_manager v1.0.0 spec
-- Target:  RDS ngtd-240902, database `ngtd`, schema `testdirectory`
-- Run as:  a user with CREATE on schema testdirectory (currently `master`)
-- Run by:  hand, after review. NOT run by CI or by clinvar_submission_manager.py
--
-- Usage (local Docker Postgres or a non-production instance first):
--   psql -h <host> -p 5432 -U <user> -d ngtd \
--        -v ON_ERROR_STOP=1 -f migrations/001_create_tables.sql
--
-- The whole script runs in one transaction: if any statement fails, nothing
-- is created. CREATE TABLE is deliberately NOT "IF NOT EXISTS" - running this
-- twice should fail loudly, not silently skip.
--
-- Additions beyond DESIGN §5 are marked [ADDED] - review/remove as needed.
--
-- Pre-flight checks (run these first and compare against the column types
-- below - the 7-column key MUST use the same types as testdirectory.inca,
-- or ON CONFLICT / joins will compare e.g. '7' to 7):
--
--   SELECT column_name, data_type
--   FROM information_schema.columns
--   WHERE table_schema = 'testdirectory' AND table_name = 'inca'
--     AND column_name IN ('id', 'chromosome', 'start', 'reference_allele',
--                         'alternate_allele', 'ref_genome',
--                         'preferred_condition_name', 'organisation_id');
--
--   -- REFERENCES inca(id) requires inca.id to be a primary key or unique:
--   SELECT conname, contype
--   FROM pg_constraint
--   WHERE conrelid = 'testdirectory.inca'::regclass AND contype IN ('p', 'u');
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- clinvar_accession: current state, one row per variant + condition + org
-- (i.e. one row per ClinVar SCV we own or are about to own)
-- -----------------------------------------------------------------------------
CREATE TABLE testdirectory.clinvar_accession (
    id                       SERIAL PRIMARY KEY,

    -- 7-column identity key (matches select_submission_groups GROUP BY)
    chromosome               VARCHAR   NOT NULL,
    start                    INTEGER   NOT NULL,
    reference_allele         VARCHAR   NOT NULL,
    alternate_allele         VARCHAR   NOT NULL,
    ref_genome               VARCHAR   NOT NULL,
    preferred_condition_name VARCHAR   NOT NULL,
    organisation_id          VARCHAR   NOT NULL,  -- ClinVar org ID, e.g. '288359' (CUH), '509428' (NUH)

    -- ClinVar identifiers - write-once (never in the upsert's DO UPDATE SET)
    local_id                 VARCHAR   NOT NULL,  -- generated at first insert; never overwritten
    linking_id               VARCHAR   NOT NULL,  -- ClinVar localKey; stable across novel + all updates
    accession_id             VARCHAR,             -- SCV; NULL until ClinVar resolves the first submission

    -- Cache of what was last sent (compared in phase 3 to decide update vs skip)
    latest_inca_id           INTEGER   REFERENCES testdirectory.inca (id),
    latest_classification    VARCHAR,
    latest_comment           VARCHAR,
    number_of_individuals    INTEGER,             -- count last SENT as observedIn.numberOfIndividuals
                                                  -- (decided: cached, DESIGN §11 Q4). NULL for backfilled
                                                  -- rows - pandora.py never sent a count.

    last_updated            TIMESTAMP NOT NULL DEFAULT now(),

    CONSTRAINT clinvar_accession_key_uq UNIQUE (
        chromosome, start, reference_allele, alternate_allele,
        ref_genome, preferred_condition_name, organisation_id
    ),
    CONSTRAINT clinvar_accession_local_id_uq   UNIQUE (local_id),    -- [ADDED]
    CONSTRAINT clinvar_accession_linking_id_uq UNIQUE (linking_id),  -- [ADDED]
    CONSTRAINT clinvar_accession_n_individuals_chk                   -- [ADDED]
        CHECK (number_of_individuals IS NULL OR number_of_individuals >= 1)
);

-- [ADDED] An SCV must never be attached to two different groups.
-- Partial index so the many NULLs (pending novel submissions) are allowed.
CREATE UNIQUE INDEX clinvar_accession_accession_id_uq
    ON testdirectory.clinvar_accession (accession_id)
    WHERE accession_id IS NOT NULL;

COMMENT ON TABLE testdirectory.clinvar_accession IS
    'clinvar_submission_manager: current ClinVar state per variant+condition+organisation (one row per SCV).';
COMMENT ON COLUMN testdirectory.clinvar_accession.local_id IS
    'ClinVar localID. Write-once: set on first insert, never updated.';
COMMENT ON COLUMN testdirectory.clinvar_accession.linking_id IS
    'ClinVar localKey. Write-once: set on first insert, never updated.';
COMMENT ON COLUMN testdirectory.clinvar_accession.accession_id IS
    'ClinVar SCV. NULL until first submission resolves; then only set once, by the status check.';
COMMENT ON COLUMN testdirectory.clinvar_accession.latest_classification IS
    'Classification last SENT to ClinVar (not necessarily the newest inca row).';
COMMENT ON COLUMN testdirectory.clinvar_accession.number_of_individuals IS
    'numberOfIndividuals last SENT to ClinVar. NULL for backfilled rows (old tool never sent a count).';


-- -----------------------------------------------------------------------------
-- clinvar_events: history, one row per submission ATTEMPT (insert-only;
-- only clinvar_status is filled in later by the phase-1 status check)
-- -----------------------------------------------------------------------------
CREATE TABLE testdirectory.clinvar_events (
    id                     SERIAL    PRIMARY KEY,
    clinvar_accession_id   INTEGER   NOT NULL REFERENCES testdirectory.clinvar_accession (id),
    inca_id                INTEGER   REFERENCES testdirectory.inca (id),
    clinvar_submission_id  VARCHAR,            -- ClinVar batch SUB id; NULL for held/backfilled rows
    action                 VARCHAR   NOT NULL,
    action_comment         VARCHAR,
    clinvar_status         VARCHAR,            -- NULL = awaiting outcome; filled by status check
    submitted_at           TIMESTAMP DEFAULT now(),
    -- NOTE: DESIGN §5 has submitted_at NOT NULL, but DESIGN §8 says backfilled
    -- events have an unknown submission time and are left NULL. Nullable here
    -- so the backfill (Step B) can run; confirm which the spec intends.

    CONSTRAINT clinvar_events_action_chk                         -- [ADDED]
        CHECK (action IN ('novel', 'update', 'remove'))
);

-- [ADDED] Phase 1 looks up events per accession and polls unresolved ones.
CREATE INDEX clinvar_events_clinvar_accession_id_idx
    ON testdirectory.clinvar_events (clinvar_accession_id);
CREATE INDEX clinvar_events_pending_idx
    ON testdirectory.clinvar_events (clinvar_accession_id)
    WHERE clinvar_status IS NULL;

COMMENT ON TABLE testdirectory.clinvar_events IS
    'clinvar_submission_manager: one row per ClinVar submission attempt. Insert-only except clinvar_status.';
COMMENT ON COLUMN testdirectory.clinvar_events.clinvar_status IS
    'NULL while ClinVar is processing; set once by the status check.';

COMMIT;


-- =============================================================================
-- Rollback (run manually ONLY if this migration must be undone, and only
-- before the backfill / any live run has written data you need to keep):
--
--   BEGIN;
--   DROP TABLE testdirectory.clinvar_events;
--   DROP TABLE testdirectory.clinvar_accession;
--   COMMIT;
-- =============================================================================
