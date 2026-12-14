-- Human-readable codes are never private guest credentials.
ALTER TABLE links.pools DROP CONSTRAINT pools_entropy_check, DROP CONSTRAINT pools_check,
    ADD CHECK (entropy IN ('low', 'medium', 'high', 'human')),
    ADD CHECK (entropy <> 'human' OR visibility = 'client_private'),
    ADD CHECK (visibility <> 'client_private' OR
        (entropy IS NOT NULL AND entropy IN ('high', 'human') AND owner_issuer IS NOT NULL AND owner_client IS NOT NULL));
ALTER TABLE links.links DROP CONSTRAINT links_entropy_check, DROP CONSTRAINT links_check1,
    ADD CHECK (entropy IN ('low', 'medium', 'high', 'human')),
    ADD CHECK (entropy <> 'human' OR (visibility = 'client_private' AND pool_id IS NOT NULL
        AND short_code ~ '^[A-HJ-NP-Z2-9]{8}$')),
    ADD CHECK (visibility <> 'client_private' OR
        (entropy IS NOT NULL AND entropy IN ('high', 'human') AND owner_issuer IS NOT NULL AND owner_client IS NOT NULL));

-- Retain only the selector. Deleting the link must not make printed addresses reusable.
CREATE TABLE links.allocated_codes (short_code text PRIMARY KEY);
REVOKE ALL ON links.allocated_codes FROM PUBLIC, "${appRole}";
CREATE FUNCTION links.protect_code() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog
AS $$
BEGIN
    IF NEW.entropy = 'human' THEN
        INSERT INTO links.allocated_codes VALUES (NEW.short_code) ON CONFLICT DO NOTHING;
        IF FOUND THEN RETURN NEW; END IF;
    ELSIF NOT EXISTS (SELECT FROM links.allocated_codes WHERE short_code = NEW.short_code) THEN
        RETURN NEW;
    END IF;
    RAISE unique_violation USING CONSTRAINT = 'uq_links_short_code';
END
$$;
REVOKE ALL ON FUNCTION links.protect_code() FROM PUBLIC;
CREATE TRIGGER protect_code AFTER INSERT OR UPDATE OF short_code ON links.links
    FOR EACH ROW WHEN (NEW.short_code ~ '^[A-HJ-NP-Z2-9]{8}$')
    EXECUTE FUNCTION links.protect_code();

ALTER TABLE links.subscriptions ADD COLUMN language text NOT NULL DEFAULT 'en'
    CHECK (language IN ('es', 'en'));
GRANT SELECT (language) ON links.subscriptions TO "${workerRole}";
DROP FUNCTION links.subscribe_reserved_link(uuid, text);
CREATE FUNCTION links.subscribe_reserved_link(p_link_id uuid, p_email text, p_language text)
RETURNS text
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, links
AS $$
DECLARE
    target record;
BEGIN
    SELECT l.id, l.organization_id, l.is_active, l.destination_url
    INTO target
    FROM links.links AS l
    WHERE l.id = p_link_id
    FOR UPDATE OF l;

    IF NOT FOUND THEN
        RETURN 'missing';
    END IF;
    IF NOT target.is_active THEN
        RETURN 'disabled';
    END IF;
    IF target.destination_url IS NOT NULL THEN
        RETURN 'active';
    END IF;

    INSERT INTO links.subscriptions (organization_id, link_id, email, language)
    VALUES (target.organization_id, target.id, p_email, p_language)
    ON CONFLICT (link_id, email) DO NOTHING;
    RETURN 'waiting';
END
$$;

REVOKE ALL ON FUNCTION links.subscribe_reserved_link(uuid, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION links.subscribe_reserved_link(uuid, text, text) TO "${appRole}";
