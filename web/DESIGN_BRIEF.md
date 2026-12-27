# Dark-first Overview design brief

## Who it serves

Developers integrating an LLM API and the people responsible for its spend. In the first two minutes, a user needs to understand balance, create a key, make a request, and find its charge. By their two-hundredth minute, they need to scan a dense request history, isolate a cost or latency outlier, and inspect the exact receipt without losing their place.

The interface should feel like a precise instrument in a dim room: calm, technical, confident, and built around readable money. It must never feel like a hacker movie, a crypto exchange, or a generic card dashboard.

## Dark-first palette

All three studies use the same cool near-black foundation, with two raised levels and rules instead of boxes:

| Role | Value |
| --- | --- |
| Background | `#0A0C0F` |
| Raised level 1 | `#0F1217` |
| Raised level 2 | `#151A21` |
| Hairline | `#1F2630` |
| Primary text | `#E6EAF0` |
| Secondary text | `#8B95A5` |
| Tertiary, decorative only | `#566070` |

Contrast ratios are listed as background / raised level 1 / raised level 2. Primary text: 16.22:1 / 15.54:1 / 14.47:1. Secondary text: 6.47:1 / 6.20:1 / 5.78:1. Tertiary: 3.08:1 / 2.95:1 / 2.75:1, so it is limited to separators and nonessential detail. Signal options: amber `#FFB020` 10.71:1 / 10.26:1 / 9.56:1; cyan `#4DE1FF` 12.62:1 / 12.09:1 / 11.26:1; lime `#C6F432` 15.28:1 / 14.64:1 / 13.64:1.

The interface self-hosts subset IBM Plex Sans and IBM Plex Mono WOFF2 files (75,264 bytes total). Sans carries prose; the mono faces carry amounts, IDs, model names, timestamps, and the tape with tabular figures.

## Three directions considered

1. **Amber instrument** — a large spend readout, measured spend-rate trace, dense recent-request tape, and a request inspector. It favors focused diagnosis and a visible next action.
2. **Cyan telemetry** — spend-rate and median-latency traces with explicit scales, three operational readouts, then a compact request tape. It favors change-over-time and correlation.
3. **Lime ledger** — the month-to-date total leads directly into one uninterrupted ruled request tape with a running total. It favors fast cost scanning and the ledger metaphor.

**Selected: Amber instrument.** Its large spend readout and measured trace lead naturally into the request tape and receipt-like inspector, keeping cost first without turning the Overview into a chart dashboard. Amber (`#FFB020`) is the single signal for the live indicator, primary action, and newest tape row; it stays distinct from the real, text-labeled request statuses. The chosen design keeps the cyan study's comparative telemetry and the lime study's continuous ledger treatment out of the Overview so the spend instrument remains its defining hierarchy.

The three studies were isolated static mockups with labeled sample data. They were removed after selection; the production pages now use live API data and preserve existing account, billing, ledger, and security behavior.

## Screenshot critique

- **Amber:** Strong split between the spend instrument and request slip; the mobile stack preserves the amount and exposes the inspector after the tape. The trace is subdued so the primary action and newest row retain the amber signal.
- **Cyan:** The initial chart lacked usable scale context. It now labels spend-per-minute and latency ranges directly, and the comparison series is dashed so it is not distinguished by hue alone.
- **Lime:** The total and cost column remain the strongest values; the uninterrupted rules carry the table without card surfaces. Mobile rows retain time, model, status, tokens, and cost without horizontal scrolling.
- **All:** Static mockups were labeled as previews, preventing sample values or activity from being mistaken for live account data. Production screenshot review caught the fixed status line covering long mobile pages; it now follows page content, and long model names wrap within the Logs table.

Screenshot image files have been removed from the repository at the user's request. The browser test still captures responsive screenshots locally when run; `.gitignore` keeps those generated files out of future commits.

The production interface is dark-first; the hand-tuned light theme remains optional. A compact navigation rail, persistent workspace status, mobile drawer, and docked Logs inspector carry the selected direction across the product without changing payment, ledger, authentication, or security semantics.

## Validation

`npm run build` succeeds. `npm run test:e2e` passes the signup-to-first-request flow, verifies it stays under two minutes, checks 375 px horizontal overflow, keyboard interactions, safe text rendering, browser console errors, and CSP violations. The test captures screenshots locally, but they are not retained in the repository. `python -m pytest -q` passes all 81 backend tests.
