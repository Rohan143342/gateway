-- Phase 2: charge the approved 5% top-up fee on top of purchased credit.
UPDATE price_versions
SET topup_fee_bps = 500,
    notes = concat_ws(' ', notes, 'Phase 2 top-up fee is 5% added to purchased credit.')
WHERE version_tag = 'v2026-12-17-openai';
