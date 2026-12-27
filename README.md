# Helios LLM Gateway

FastAPI, Postgres, LiteLLM, Stripe, Redis, Caddy, and Next.js gateway for OpenAI-compatible model requests.

## Implementation status

The existing account ledger, atomic hold/settle path, hashed API keys, session authentication, pricing, and Stripe
payments remain the billing and authorization foundation. Workspace membership, additive database migration,
workspace-scoped settings, and workspace-scoped endpoints are implemented, but this console has not yet been
independently security-reviewed or validated against a production Postgres/S3 deployment.

Google sign-in uses an OIDC authorization-code flow with state, nonce, PKCE, signature and claim verification.
To enable it, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Set `GOOGLE_REDIRECT_URI` if needed; otherwise
the callback is `${PUBLIC_WEB_URL}/v1/auth/google/callback`. Register that exact URL with Google. The Google
subject is stored as a unique identity and a verified Google email can link to an existing account.
The public model catalog does not require a workspace. Email signups create their personal workspace only after
the address is verified and the user successfully signs in.

Production Compose startup requires an explicitly set `ADMIN_BOOTSTRAP_TOKEN` of at least 32 characters; the
development placeholder is not accepted. The chat settlement code prices cache creation in distinct 5-minute
and 1-hour tiers when provider usage reports them. If a stream is interrupted before usage arrives, the gateway
settles against the conservative prompt bound and any observed output rather than releasing the hold at zero.

The workspace console currently includes:

- Activity totals and comparisons, model/key breakdowns, filtered metadata-only request logs, pagination, and CSV export.
- Workspace and key model allowlists and monthly budget checks in the transactional request hold path.
- Key expiry, last-used metadata, RPM limits, preset expansion before strict request validation, and workspace routing settings.
- `gateway/auto` request-aware chat routing across active priced models. It filters by context, tool/JSON support, price caps, provider preferences, and account/workspace/key model policies, then ranks eligible choices using the workspace strategy and persisted 14-day request outcomes. Responses expose the selected model and routing strategy in `X-Gateway-*` headers.
- Workspace member roles (owner/admin/viewer) and server-side workspace scoping.
- Optional content retention settings (off by default); request prompts and outputs are not part of log responses.
- A LiteLLM registry discovery and calibration pipeline. Registry pricing/capability snapshots are recorded for every candidate; rates are applied only to matching, already-enabled healthy deployments. Discovery entries remain `verification_pending` and are never activated by the sync.

Workspace BYOK ciphertext storage and S3-compatible file upload APIs are present but are not used to route requests
or execute file workflows. BYOK needs a deployment-provisioned `BYOK_ENCRYPTION_KEY`; file storage needs
`FILES_S3_*` configuration. Uploads are limited to 20 MiB per file and 100 MiB per workspace, with a small MIME
allowlist. These are preview features, not production-ready storage services.

The dashboard uses Next.js, React, and plain CSS. The workspace pages are being connected incrementally; items marked
unavailable or disabled in the UI are not active features.

LiteLLM registry entries are imported as `verification_pending` candidates only. Their rate snapshots are reference
metadata until they match an existing healthy, enabled provider deployment; only active, versioned `model_prices`
rows can be called through `/v1/models` and the chat request path. Automatic routing benchmarks models from persisted
request outcomes, so an uncalled model has no live performance calibration. The current proxy integration serves chat completions only. Other discovered
surfaces (such as embeddings, audio, image, and reranking) remain non-callable until their request schemas, price bounds,
provider credentials, and settlement behavior are implemented and reviewed.

To preview the full registry pinned in `litellm/requirements.lock` without changing the catalog, run
`python scripts/sync_litellm_registry.py --dry-run`. To import candidates, set `ADMIN_BOOTSTRAP_TOKEN` in the
environment and run `python scripts/sync_litellm_registry.py` while the gateway is reachable. It records registry
pricing and capability snapshots, recalibrates matching enabled deployments, and always reports zero activations.

Postgres migrations are additive and tracked. The ledger hold and settlement remain the only way to reserve and
charge usage.

## Not production-ready / intentionally disabled

- **BYOK request routing** is preview-only. Workspace keys are encrypted and can enable chat-only BYOK routing, but
  provider isolation, key rotation, operational auditing, and all non-chat surfaces still need review.
- **External hosted plugins** remain disabled. The workspace console includes an allowlisted local plugin registry
  with text uppercase and JSON formatting plugins; arbitrary code and outbound network execution remain disabled.
- **File retrieval and model use** are disabled. Upload storage is wired to S3-compatible APIs, but malware scanning,
  lifecycle deletion guarantees, retrieval authorization, and token/budget bounds are not complete.
- **Classifier execution** is disabled. Rules can be stored as workspace metadata only; they are never evaluated on
  prompt content or used to change routing.
- **Workspace webhook delivery** is not enabled. Outbound URL delivery needs an explicit egress/SSRF policy and
  operational retry controls before it is safe to expose.
- **Multi-workspace production operations**, migration rollout, concurrency behavior, accessibility scores, and browser
  flows require deployment-level validation; passing local tests alone is not a production-readiness claim.

Run all tests with `python -m pytest -q`. Build the web application with `npm run build` from `web/`.
