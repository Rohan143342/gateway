ALTER TABLE model_catalog_discoveries
    DROP CONSTRAINT IF EXISTS model_catalog_discoveries_provider_name_check;

ALTER TABLE model_catalog_discoveries
    ADD CONSTRAINT model_catalog_discoveries_provider_name_check
    CHECK (provider_name ~ '^[a-z0-9][a-z0-9_-]{0,63}$');
