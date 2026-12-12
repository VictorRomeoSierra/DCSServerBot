CREATE TABLE IF NOT EXISTS csar_campaign_state (
    server_name text PRIMARY KEY,
    legacy_owner text NOT NULL,
    current_campaign text NOT NULL,
    legacy_imported boolean NOT NULL DEFAULT false
);
ALTER TABLE csar_campaign_state
    ADD COLUMN IF NOT EXISTS legacy_imported boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS csar_wounded_campaign (
    datestamp TIMESTAMP DEFAULT now(),
    id text NOT NULL,
    coalition int,
    country int,
    pos jsonb,
    coordinates text,
    unitname text,
    typename text,
    playername text,
    ucid text,
    freq text,
    voice text,
    server_name text NOT NULL,
    campaign_id text NOT NULL,
    CONSTRAINT csar_wounded_campaign_pkey PRIMARY KEY (id, server_name, campaign_id)
);