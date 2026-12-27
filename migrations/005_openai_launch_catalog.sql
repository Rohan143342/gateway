-- Phase 1 launch catalog: only documented, active OpenAI Chat Completions models.
ALTER TABLE model_prices
    ADD COLUMN IF NOT EXISTS max_input_tokens INTEGER CHECK (max_input_tokens IS NULL OR max_input_tokens > 0),
    ADD COLUMN IF NOT EXISTS catalog_source_url TEXT,
    ADD COLUMN IF NOT EXISTS pricing_source_url TEXT,
    ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ;

UPDATE price_versions SET is_active = FALSE WHERE is_active = TRUE;
UPDATE model_prices SET is_active = FALSE WHERE is_active = TRUE;
UPDATE provider_endpoints SET is_enabled = FALSE WHERE is_enabled = TRUE;

INSERT INTO price_versions (
    id, version_tag, effective_from, default_markup_bps, topup_fee_bps,
    topup_flat_nano, is_active, notes
)
VALUES (
    '55555555-5555-5555-5555-555555555555',
    'v2026-12-17-openai',
    now(),
    0,
    0,
    0,
    TRUE,
    'OpenAI launch catalog. Provider rates verified against official model and pricing pages; Phase 1 applies no model markup or top-up fee.'
)
ON CONFLICT (version_tag) DO NOTHING;

INSERT INTO model_prices (
    price_version_id, public_model_id, display_name, provider_name, upstream_model_id,
    context_window, max_input_tokens, max_output_tokens, long_context_threshold,
    input_nano_per_tok, output_nano_per_tok, cached_read_nano_per_tok,
    cache_write_5m_nano_per_tok, cache_write_1h_nano_per_tok,
    long_input_nano_per_tok, long_output_nano_per_tok, long_cached_read_nano_per_tok,
    markup_bps_override, supports_tools, supports_json_mode, supports_caching, is_active,
    catalog_source_url, pricing_source_url, verified_at
) VALUES
(
    '55555555-5555-5555-5555-555555555555',
    'openai/gpt-5.4',
    'GPT-5.4',
    'openai',
    'gpt-5.4-2026-03-05',
    1050000, 922000, 128000, 272000,
    2500, 15000, 250,
    0, 0,
    5000, 22500, 500,
    0, TRUE, TRUE, TRUE, TRUE,
    'https://developers.openai.com/api/docs/models/gpt-5.4',
    'https://developers.openai.com/api/docs/pricing',
    now()
),
(
    '55555555-5555-5555-5555-555555555555',
    'openai/gpt-5.4-mini',
    'GPT-5.4 mini',
    'openai',
    'gpt-5.4-mini-2026-03-17',
    400000, 272000, 128000, NULL,
    750, 4500, 75,
    0, 0,
    NULL, NULL, NULL,
    0, TRUE, TRUE, TRUE, TRUE,
    'https://developers.openai.com/api/docs/models/gpt-5.4-mini',
    'https://developers.openai.com/api/docs/pricing',
    now()
)
ON CONFLICT (price_version_id, public_model_id, provider_name) DO NOTHING;

INSERT INTO provider_endpoints (
    provider_name, deployment_id, public_model_id, priority, is_enabled, health_status
) VALUES
    ('openai', 'openai-gpt-5.4', 'openai/gpt-5.4', 100, TRUE, 'healthy'),
    ('openai', 'openai-gpt-5.4-mini', 'openai/gpt-5.4-mini', 100, TRUE, 'healthy')
ON CONFLICT (deployment_id) DO NOTHING;
