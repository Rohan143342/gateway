"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useRouter } from "next/navigation";

type Mode = "login" | "signup" | "verify" | "forgot" | "reset";

export default function AuthPage() {
  const router = useRouter();
  const brandName = process.env.NEXT_PUBLIC_BRAND_NAME?.trim() || "Gateway";
  const [mode, setMode] = useState<Mode>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [country, setCountry] = useState("IN");
  const [token, setToken] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [googleEnabled, setGoogleEnabled] = useState(false);
  const [busy, setBusy] = useState(false);
  const [showPassword, setShowPassword] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.hash.slice(1));
    const vt = params.get("verify_token");
    const rt = params.get("reset_token");
    if (vt) {
      setMode("verify");
      setToken(vt);
    } else if (rt) {
      setMode("reset");
      setToken(rt);
    }

    const oauthError = new URLSearchParams(window.location.search).get("error");
    const oauthMessages: Record<string, string> = {
      google_not_configured: "Google sign-in is not configured.",
      google_access_denied: "Google sign-in was cancelled.",
      google_state_invalid: "Google sign-in expired. Try again.",
      google_identity_conflict: "This email is linked to another Google account.",
      google_account_unavailable: "This account cannot sign in right now.",
      google_auth_failed: "Google sign-in could not be completed. Try again.",
    };
    if (oauthError) {
      setError(oauthMessages[oauthError] || "Google sign-in could not be completed. Try again.");
      window.history.replaceState(null, "", window.location.pathname);
    }

    let active = true;
    fetch("/v1/auth/google/status")
      .then(async (response) => {
        if (!response.ok) throw new Error("Unable to load Google sign-in status");
        return response.json();
      })
      .then((data: { enabled?: boolean }) => {
        if (active) setGoogleEnabled(data.enabled === true);
      })
      .catch(() => {
        if (active) setGoogleEnabled(false);
      });
    return () => {
      active = false;
    };
  }, []);

  const passwordScore = useMemo(() => {
    if (!password) return 0;
    let score = 0;
    if (password.length >= 10) score++;
    if (/[a-z]/.test(password) && /[A-Z]/.test(password)) score++;
    if (/\d/.test(password)) score++;
    if (/[^A-Za-z0-9]/.test(password)) score++;
    return score;
  }, [password]);

  async function postJson(path: string, body: Record<string, unknown>) {
    const resp = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      body: JSON.stringify(body),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data?.error?.message || "Request failed");
    return data;
  }

  function switchMode(nextMode: Mode) {
    setMode(nextMode);
    setError("");
    setMessage("");
  }

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    setError("");
    setMessage("");
    setBusy(true);
    try {
      if (mode === "login") {
        await postJson("/v1/auth/login", { email, password });
        router.push("/dashboard");
      } else if (mode === "signup") {
        await postJson("/v1/auth/signup", { email, password, country_code: country || undefined });
        setMessage("Account created. Check your email for the verification link.");
        setPassword("");
      } else if (mode === "verify") {
        await postJson("/v1/auth/verify-email", { token });
        window.history.replaceState(null, "", window.location.pathname);
        setMessage("Email verified. You can now sign in.");
        setMode("login");
      } else if (mode === "forgot") {
        await postJson("/v1/auth/forgot-password", { email });
        setMessage("If an account exists for that email, a reset link has been sent.");
      } else if (mode === "reset") {
        await postJson("/v1/auth/reset-password", { token, new_password: password });
        window.history.replaceState(null, "", window.location.pathname);
        setMessage("Password reset complete. You can now sign in.");
        setPassword("");
        setMode("login");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed");
    } finally {
      setBusy(false);
    }
  }

  const isCredentialsMode = mode === "login" || mode === "signup";
  const title =
    mode === "login" ? "Welcome back" :
    mode === "signup" ? "Create your account" :
    mode === "verify" ? "Verify your email" :
    mode === "forgot" ? "Reset your password" :
    "Choose a new password";

  const submitLabel = busy
    ? "Please wait…"
    : mode === "signup"
      ? "Create account"
      : mode === "verify"
        ? "Verify email"
        : mode === "forgot"
          ? "Send reset link"
          : mode === "reset"
            ? "Save new password"
            : "Sign in";

  const headingDescription =
    mode === "login" ? "Sign in to manage your models, keys, and workspace." :
    mode === "signup" ? "Create a workspace and start building with one API." :
    mode === "verify" ? "Confirm your email address to activate your account." :
    mode === "forgot" ? "Enter your email and we’ll send a reset link if an account exists." :
    "Choose a new password to secure your account.";

  return (
    <div className="auth-page">
      <aside className="auth-showcase" aria-label={`${brandName} overview`}>
        <Link className="auth-brand" href="/" aria-label={`${brandName} home`}>
          <span className="auth-brand-mark" aria-hidden="true"><i /></span>
          <span>{brandName.toLowerCase()}</span>
        </Link>
        <div className="auth-showcase-copy">
          <p className="auth-kicker">THE TAPE / API SPEND CONTROL</p>
          <h1>Measure model spend request by request.</h1>
          <p>A prepaid gateway with a request ledger, verified model rates, and workspace-level keys.</p>
          <div className="auth-proof-grid">
            <div><strong>Exact charges</strong><span>Token costs on every request</span></div>
            <div><strong>Key limits</strong><span>Spend and model restrictions</span></div>
            <div><strong>Metadata logs</strong><span>Prompts and outputs stay out</span></div>
          </div>
        </div>
        <p className="auth-showcase-foot">Balance, usage, and keys stay in view.</p>
      </aside>

      <section className="auth-panel" aria-labelledby="auth-heading">
        <Link className="auth-mobile-brand" href="/" aria-label={`${brandName} home`}>
          <span className="auth-brand-mark" aria-hidden="true"><i /></span>
          <span>{brandName.toLowerCase()}</span>
        </Link>

        <div className="auth-card">
          {isCredentialsMode && (
            <div className="auth-tabs" aria-label="Authentication mode">
              <button type="button" aria-pressed={mode === "login"} className={mode === "login" ? "active" : ""} onClick={() => switchMode("login")}>Sign In</button>
              <button type="button" aria-pressed={mode === "signup"} className={mode === "signup" ? "active" : ""} onClick={() => switchMode("signup")}>Sign Up</button>
            </div>
          )}

          <div className="auth-heading">
            <p>{mode === "signup" ? "Start building today" : mode === "login" ? "Your workspace is ready" : "Account recovery"}</p>
            <h2 id="auth-heading">{title}</h2>
            <span className="auth-heading-description">{headingDescription}</span>
          </div>

          {isCredentialsMode && googleEnabled && (
            <>
              <button
                type="button"
                className="google-button"
                onClick={() => window.location.assign("/v1/auth/google")}
                disabled={busy}
              >
                <span className="google-mark" aria-hidden="true">G</span>
                Continue with Google
              </button>
              <div className="auth-divider"><span>or continue with email</span></div>
            </>
          )}

          <form onSubmit={handleSubmit} className="auth-form">
            {(mode === "login" || mode === "signup" || mode === "forgot") && (
              <div className="auth-field">
                <label htmlFor="auth-email">Email address</label>
                <input
                  id="auth-email"
                  type="email"
                  className="input"
                  required
                  autoComplete="email"
                  placeholder="you@company.com"
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                />
              </div>
            )}

            {(mode === "verify" || mode === "reset") && (
              <div className="auth-field">
                <label htmlFor="auth-token">{mode === "verify" ? "Verification token" : "Reset token"}</label>
                <input
                  id="auth-token"
                  type="text"
                  className="input"
                  required
                  value={token}
                  onChange={(event) => setToken(event.target.value)}
                />
              </div>
            )}

            {(mode === "login" || mode === "signup" || mode === "reset") && (
              <div className="auth-field">
                <div className="auth-label-row">
                  <label htmlFor="auth-password">{mode === "reset" ? "New password" : "Password"}</label>
                  {mode === "login" && <button type="button" className="auth-text-button" onClick={() => switchMode("forgot")}>Forgot password?</button>}
                </div>
                <div className="password-field">
                  <input
                    id="auth-password"
                    type={showPassword ? "text" : "password"}
                    className="input"
                    required
                    minLength={mode === "login" ? 1 : 10}
                    maxLength={128}
                    autoComplete={mode === "login" ? "current-password" : "new-password"}
                    placeholder={mode === "login" ? "Enter your password" : "At least 10 characters"}
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                  />
                  <button
                    type="button"
                    className="password-toggle"
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    aria-pressed={showPassword}
                    onClick={() => setShowPassword((visible) => !visible)}
                  >
                    {showPassword ? "Hide" : "Show"}
                  </button>
                </div>
                {mode === "signup" && password && (
                  <div className="password-strength" aria-label={`Password strength ${passwordScore} out of 4`} aria-live="polite">
                    <div className="password-strength-bars">
                      {[1, 2, 3, 4].map((level) => <span key={level} className={passwordScore >= level ? "filled" : ""} />)}
                    </div>
                    <span>{passwordScore <= 1 ? "Weak" : passwordScore <= 3 ? "Good" : "Strong"}</span>
                  </div>
                )}
              </div>
            )}

            {mode === "signup" && (
              <div className="auth-field">
                <label htmlFor="auth-country">Country or region code</label>
                <input
                  id="auth-country"
                  type="text"
                  className="input"
                  required
                  minLength={2}
                  maxLength={2}
                  pattern="[A-Za-z]{2}"
                  autoComplete="country"
                  aria-describedby="auth-country-help"
                  placeholder="IN"
                  value={country}
                  onChange={(event) => setCountry(event.target.value.toUpperCase())}
                />
                <span className="auth-field-help" id="auth-country-help">Use the two-letter code for your country, such as IN or US.</span>
              </div>
            )}

            {message && <div className="auth-notice auth-success" role="status">{message}</div>}
            {error && <div className="auth-notice auth-error" role="alert">{error}</div>}

            <button type="submit" className="auth-submit" disabled={busy}>
              {submitLabel}
              {!busy && <span aria-hidden="true">→</span>}
            </button>
          </form>

          {mode === "signup" && (
            <p className="auth-terms">By creating an account, you agree to the service terms and privacy policy.</p>
          )}
          {mode === "signup" && message && (
            <button type="button" className="auth-back" onClick={() => switchMode("verify")}>Verify Email</button>
          )}
          {mode === "forgot" && (
            <button type="button" className="auth-back" onClick={() => switchMode("login")}>← Back to sign in</button>
          )}
          {mode !== "login" && mode !== "signup" && mode !== "forgot" && (
            <button type="button" className="auth-back" onClick={() => switchMode("login")}>← Back to sign in</button>
          )}
        </div>
      </section>
    </div>
  );
}
