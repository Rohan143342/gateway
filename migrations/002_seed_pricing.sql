-- 002_seed_pricing.sql
-- Initial versioned price table (v2026-12-17) with 10% (1000 bps) default token markup, 0% top-up fee.
-- Prices are base provider cost in nano-USD per token ($1.00 / 1M tokens = 1000 nano_usd/token).

INSERT INTO price_versions (id, version_tag, effective_from, default_markup_bps, topup_fee_bps, topup_flat_nano, is_active, notes)
VALUES (
    '11111111-1111-1111-1111-111111111111',
    'v2026-12-17',
    timezone('utc', now()),
    1000,
    0,
    0,
    TRUE,
    'Launch price table across OpenAI, Anthropic, Google Gemini, AWS Bedrock, Groq, Together, Fireworks, and self-hosted vLLM'
)
ON CONFLICT (version_tag) DO NOTHING;

INSERT INTO model_prices (
    price_version_id, public_model_id, display_name, provider_name, upstream_model_id,
    context_window, max_output_tokens, long_context_threshold,
    input_nano_per_tok, output_nano_per_tok, cached_read_nano_per_tok,
    cache_write_5m_nano_per_tok, cache_write_1h_nano_per_tok,
    long_input_nano_per_tok, long_output_nano_per_tok, long_cached_read_nano_per_tok,
    supports_tools, supports_json_mode, supports_caching, is_active
) VALUES
-- OpenAI
('11111111-1111-1111-1111-111111111111', 'openai/gpt-4o', 'GPT-4o', 'openai', 'gpt-4o',
 128000, 16384, NULL, 2500, 10000, 1250, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'openai/gpt-4o-mini', 'GPT-4o mini', 'openai', 'gpt-4o-mini',
 128000, 16384, NULL, 150, 600, 75, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'openai/gpt-5', 'GPT-5', 'openai', 'gpt-5',
 400000, 128000, 272000, 1250, 10000, 125, 0, 0, 2500, 20000, 250, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'openai/o3', 'OpenAI o3', 'openai', 'o3',
 200000, 100000, NULL, 2000, 8000, 500, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'openai/o4-mini', 'OpenAI o4-mini', 'openai', 'o4-mini',
 200000, 100000, NULL, 1100, 4400, 275, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

-- Anthropic (direct + AWS Bedrock multi-provider)
('11111111-1111-1111-1111-111111111111', 'anthropic/claude-sonnet-5-5', 'Claude Sonnet 5.5', 'anthropic', 'claude-sonnet-5-5',
 1000000, 64000, NULL, 2000, 10000, 100, 2500, 4000, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'anthropic/claude-sonnet-5-5', 'Claude Sonnet 5.5 (Bedrock)', 'bedrock', 'bedrock/anthropic.claude-sonnet-5-5-v1:0',
 1000000, 64000, NULL, 2000, 10000, 100, 2500, 4000, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'anthropic/claude-opus-5-5', 'Claude Opus 5.5', 'anthropic', 'claude-opus-5-5',
 1000000, 64000, NULL, 4000, 20000, 200, 5000, 8000, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'anthropic/claude-haiku-5-5', 'Claude Haiku 5.5', 'anthropic', 'claude-haiku-5-5',
 200000, 64000, 100000, 100, 500, 10, 125, 200, 500, 2500, 50, TRUE, TRUE, TRUE, TRUE),

-- Google Gemini
('11111111-1111-1111-1111-111111111111', 'google/gemini-2.5-flash', 'Gemini 2.5 Flash', 'gemini', 'gemini/gemini-2.5-flash',
 1048576, 65536, NULL, 300, 2500, 30, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'google/gemini-2.5-pro', 'Gemini 2.5 Pro', 'gemini', 'gemini/gemini-2.5-pro',
 1048576, 65536, 200000, 1250, 10000, 125, 0, 0, 2500, 15000, 250, TRUE, TRUE, TRUE, TRUE),

-- Open-weight providers (Groq, Together, Fireworks, Self-hosted vLLM)
('11111111-1111-1111-1111-111111111111', 'meta-llama/llama-3.1-8b-instruct', 'Llama 3.1 8B Instruct (Groq)', 'groq', 'groq/llama-3.1-8b-instant',
 128000, 8192, NULL, 50, 50, 25, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'meta-llama/llama-3.1-8b-instruct', 'Llama 3.1 8B Instruct (Together)', 'together_ai', 'together_ai/meta-llama/Meta-Llama-3.1-8B-Instruct-Turbo',
 128000, 8192, NULL, 180, 180, 180, 0, 0, NULL, NULL, NULL, TRUE, TRUE, FALSE, TRUE),

('11111111-1111-1111-1111-111111111111', 'meta-llama/llama-3.1-8b-instruct', 'Llama 3.1 8B Instruct (Fireworks)', 'fireworks_ai', 'fireworks_ai/accounts/fireworks/models/llama-v3p1-8b-instruct',
 128000, 8192, NULL, 200, 200, 100, 0, 0, NULL, NULL, NULL, TRUE, TRUE, TRUE, TRUE),

('11111111-1111-1111-1111-111111111111', 'vllm/llama-3.1-8b-instruct', 'Llama 3.1 8B Instruct (Self-hosted vLLM)', 'hosted_vllm', 'hosted_vllm/meta-llama/Llama-3.1-8B-Instruct',
 128000, 8192, NULL, 40, 80, 40, 0, 0, NULL, NULL, NULL, TRUE, TRUE, FALSE, TRUE)
ON CONFLICT (price_version_id, public_model_id, provider_name) DO NOTHING;

INSERT INTO provider_endpoints (provider_name, deployment_id, public_model_id, priority, is_enabled, health_status)
VALUES
('openai', 'openai-gpt-4o', 'openai/gpt-4o', 100, TRUE, 'healthy'),
('openai', 'openai-gpt-4o-mini', 'openai/gpt-4o-mini', 100, TRUE, 'healthy'),
('openai', 'openai-gpt-5', 'openai/gpt-5', 100, TRUE, 'healthy'),
('openai', 'openai-o3', 'openai/o3', 100, TRUE, 'healthy'),
('openai', 'openai-o4-mini', 'openai/o4-mini', 100, TRUE, 'healthy'),
('anthropic', 'anthropic-claude-sonnet-5-5', 'anthropic/claude-sonnet-5-5', 100, TRUE, 'healthy'),
('bedrock', 'bedrock-claude-sonnet-5-5', 'anthropic/claude-sonnet-5-5', 90, TRUE, 'healthy'),
('anthropic', 'anthropic-claude-opus-5-5', 'anthropic/claude-opus-5-5', 100, TRUE, 'healthy'),
('anthropic', 'anthropic-claude-haiku-5-5', 'anthropic/claude-haiku-5-5', 100, TRUE, 'healthy'),
('gemini', 'gemini-2.5-flash', 'google/gemini-2.5-flash', 100, TRUE, 'healthy'),
('gemini', 'gemini-2.5-pro', 'google/gemini-2.5-pro', 100, TRUE, 'healthy'),
('groq', 'groq-llama-3.1-8b', 'meta-llama/llama-3.1-8b-instruct', 100, TRUE, 'healthy'),
('together_ai', 'together-llama-3.1-8b', 'meta-llama/llama-3.1-8b-instruct', 90, TRUE, 'healthy'),
('fireworks_ai', 'fireworks-llama-3.1-8b', 'meta-llama/llama-3.1-8b-instruct', 80, TRUE, 'healthy'),
('hosted_vllm', 'vllm-llama-3.1-8b', 'vllm/llama-3.1-8b-instruct', 100, TRUE, 'healthy')
ON CONFLICT (deployment_id) DO NOTHING;
