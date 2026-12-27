CREATE TABLE IF NOT EXISTS model_catalog_discoveries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_name TEXT NOT NULL CHECK (
        provider_name IN (
            'openai',
            'anthropic',
            'gemini',
            'bedrock',
            'groq',
            'together_ai',
            'fireworks_ai',
            'hosted_vllm'
        )
    ),
    upstream_model_id TEXT NOT NULL CHECK (length(upstream_model_id) BETWEEN 1 AND 256),
    litellm_model_id TEXT NOT NULL CHECK (length(litellm_model_id) BETWEEN 1 AND 256),
    api_surface TEXT NOT NULL CHECK (
        api_surface IN (
            'chat_completions',
            'text_completions',
            'responses',
            'embeddings',
            'image_generation',
            'image_edit',
            'audio_transcription',
            'audio_speech',
            'video',
            'realtime',
            'moderation',
            'rerank',
            'decisions',
            'evaluation',
            'guardrail',
            'other'
        )
    ),
    display_name TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 256),
    catalog_source_url TEXT NOT NULL CHECK (catalog_source_url ~ '^https://'),
    pricing_source_url TEXT CHECK (
        pricing_source_url IS NULL OR pricing_source_url ~ '^https://'
    ),
    terms_source_url TEXT CHECK (
        terms_source_url IS NULL OR terms_source_url ~ '^https://'
    ),
    capabilities JSONB NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(capabilities) = 'object'),
    review_status TEXT NOT NULL DEFAULT 'discovered' CHECK (
        review_status IN ('discovered', 'in_review', 'rejected')
    ),
    review_notes TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    reviewed_at TIMESTAMPTZ,
    UNIQUE (provider_name, litellm_model_id, api_surface)
);

CREATE INDEX IF NOT EXISTS idx_model_catalog_discoveries_review
    ON model_catalog_discoveries (review_status, provider_name, api_surface);
