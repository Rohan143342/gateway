ALTER TABLE model_catalog_discoveries
    ADD COLUMN IF NOT EXISTS registry_pricing JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS registry_version TEXT;

ALTER TABLE model_prices
    ADD COLUMN IF NOT EXISTS supports_vision BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS supports_reasoning BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE model_catalog_discoveries
    DROP CONSTRAINT IF EXISTS model_catalog_discoveries_registry_pricing_object;

ALTER TABLE model_catalog_discoveries
    ADD CONSTRAINT model_catalog_discoveries_registry_pricing_object
    CHECK (jsonb_typeof(registry_pricing) = 'object');
