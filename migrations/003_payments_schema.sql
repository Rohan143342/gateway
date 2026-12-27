-- 003_payments_schema.sql
-- Phase 2: Stripe Checkout, signed/idempotent webhooks, refunds, disputes, tax, fraud controls, and provider reconciliation.

ALTER TABLE users
    ADD COLUMN IF NOT EXISTS trust_tier TEXT NOT NULL DEFAULT 'new' CHECK (trust_tier IN ('new', 'verified_payer', 'trusted')),
    ADD COLUMN IF NOT EXISTS first_topup_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS stripe_payments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    checkout_session_id TEXT NOT NULL UNIQUE,
    payment_intent_id TEXT UNIQUE,
    charge_id TEXT,
    gross_cents BIGINT NOT NULL CHECK (gross_cents > 0),
    tax_cents BIGINT NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
    fee_cents BIGINT NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
    credit_nano BIGINT NOT NULL CHECK (credit_nano > 0),
    refunded_nano BIGINT NOT NULL DEFAULT 0 CHECK (refunded_nano >= 0),
    currency CHAR(3) NOT NULL DEFAULT 'USD' CHECK (currency = 'USD'),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'completed', 'partially_refunded', 'refunded', 'disputed', 'expired')),
    country_code CHAR(2),
    tax_exempt_status TEXT,
    invoice_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE INDEX IF NOT EXISTS idx_stripe_payments_user ON stripe_payments(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_stripe_payments_charge ON stripe_payments(charge_id) WHERE charge_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS stripe_webhook_events (
    stripe_event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now())
);

CREATE TABLE IF NOT EXISTS stripe_disputes (
    stripe_dispute_id TEXT PRIMARY KEY,
    charge_id TEXT NOT NULL,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    amount_nano BIGINT NOT NULL CHECK (amount_nano >= 0),
    status TEXT NOT NULL,
    reason TEXT,
    tax_cents_unreversed BIGINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    closed_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS reconciliation_reports (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider_name TEXT NOT NULL,
    report_date DATE NOT NULL,
    gateway_base_cost_nano BIGINT NOT NULL,
    gateway_billed_nano BIGINT NOT NULL,
    provider_invoice_nano BIGINT NOT NULL,
    delta_nano BIGINT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('matched', 'discrepancy')),
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT timezone('utc', now()),
    UNIQUE (provider_name, report_date)
);
