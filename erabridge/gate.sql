-- Holds every item that ERA could serve until the gate process has released exactly that content.
--
-- ERA checks an item's validity window when it reads. This trigger sets the start of the window to the year 3000
-- unless the item is released. ERA's own reviews, statuses and queries stay as they are.
--
-- {gate} is the role of the gate process and {era} is ERA's schema. ERA's role gets no rights here, so ERA cannot
-- release anything. It does own its own table, so it could remove the trigger. The gate process checks for that,
-- and agents do not rely on this hold in any case.

CREATE SCHEMA IF NOT EXISTS approval_gate AUTHORIZATION {gate};
REVOKE ALL ON SCHEMA approval_gate FROM PUBLIC;
SET LOCAL ROLE {gate};

CREATE TABLE IF NOT EXISTS approval_gate.releases (
    era_schema TEXT NOT NULL, artifact TEXT NOT NULL, fingerprint TEXT NOT NULL, content_hash BYTEA NOT NULL,
    PRIMARY KEY (era_schema, artifact)
);
CREATE TABLE IF NOT EXISTS approval_gate.submissions (
    era_schema TEXT NOT NULL, artifact TEXT NOT NULL, version INTEGER NOT NULL, fingerprint TEXT NOT NULL,
    content_hash BYTEA NOT NULL, location TEXT NOT NULL, proposed BOOLEAN NOT NULL DEFAULT false, error TEXT,
    PRIMARY KEY (era_schema, artifact, fingerprint)
);
CREATE TABLE IF NOT EXISTS approval_gate.windows (   -- The window that ERA itself asked for.
    era_schema TEXT NOT NULL, artifact TEXT NOT NULL, valid_from DOUBLE PRECISION,
    PRIMARY KEY (era_schema, artifact)
);

CREATE OR REPLACE FUNCTION approval_gate.held_from() RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE AS $$ SELECT 32503680000::double precision $$;

-- Statuses that ERA never serves. Any other status, including one added later, is held.
CREATE OR REPLACE FUNCTION approval_gate.never_served(status TEXT) RETURNS BOOLEAN
LANGUAGE sql IMMUTABLE AS $$ SELECT status IN ('новый', 'отклонён', 'карантин', 'отозван') $$;

-- Covers everything that changes what an agent reads or when ERA offers it.
CREATE OR REPLACE FUNCTION approval_gate.fingerprint(item JSONB) RETURNS TEXT
LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(sha256(convert_to(jsonb_build_array(
        item->'id', item->'version', item->'kind', item->'class_key', item->'env', item->'title', item->'body',
        item->'preconditions', item->'pre_json', item->'beacon_json', item->'author_id')::text, 'UTF8')), 'hex')
$$;

CREATE OR REPLACE FUNCTION approval_gate.hold() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NEW.retired <> 0 OR approval_gate.never_served(NEW.status) THEN
        RETURN NEW;
    END IF;
    IF EXISTS (SELECT 1 FROM approval_gate.releases r WHERE r.era_schema = TG_TABLE_SCHEMA AND r.artifact = NEW.id
               AND r.fingerprint = approval_gate.fingerprint(to_jsonb(NEW))) THEN
        IF NEW.valid_from = approval_gate.held_from() THEN
            NEW.valid_from := (SELECT w.valid_from FROM approval_gate.windows w
                               WHERE w.era_schema = TG_TABLE_SCHEMA AND w.artifact = NEW.id);
        END IF;
    ELSIF NEW.valid_from IS DISTINCT FROM approval_gate.held_from() THEN
        INSERT INTO approval_gate.windows VALUES (TG_TABLE_SCHEMA, NEW.id, NEW.valid_from)
        ON CONFLICT (era_schema, artifact) DO UPDATE SET valid_from = excluded.valid_from;
        NEW.valid_from := approval_gate.held_from();
    END IF;
    RETURN NEW;
END $$;

RESET ROLE;
GRANT USAGE ON SCHEMA {era} TO {gate};
GRANT SELECT, UPDATE (valid_from) ON {era}.artifacts TO {gate};
CREATE OR REPLACE TRIGGER approval_gate_hold BEFORE INSERT OR UPDATE ON {era}.artifacts
    FOR EACH ROW EXECUTE FUNCTION approval_gate.hold();
-- Existing knowledge has no human approval either.
UPDATE {era}.artifacts SET valid_from = valid_from;
