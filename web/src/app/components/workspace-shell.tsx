"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import AccountMenu from "./account-menu";
import { workspaceFetch } from "../workspace-api";
import packageInfo from "../../../package.json";

type WorkspaceOption = { workspace_id: string; name: string; role: string; is_default: boolean };

const workspaceLinks = [
  { href: "/models", label: "Models" },
  { href: "/playground", label: "Chat" },
  { href: "/files", label: "Files", badge: "Beta" },
  { href: "/guardrails", label: "Guardrails" },
  { href: "/byok", label: "BYOK" },
  { href: "/routing", label: "Routing" },
  { href: "/presets", label: "Presets" },
  { href: "/tools", label: "Tools" },
  { href: "/observability", label: "Observability" },
  { href: "/classifiers", label: "Classifiers", badge: "Beta" },
  { href: "/settings", label: "Settings" },
];

const productLinks = [
  { href: "/dashboard", label: "Overview" },
  { href: "/logs", label: "Logs" },
  { href: "/keys", label: "Keys" },
  { href: "/credits", label: "Credits" },
  { href: "/docs", label: "Docs" },
];

const announcementText = process.env.NEXT_PUBLIC_ANNOUNCEMENT_TEXT?.trim() || "";
const deploymentRegion = process.env.NEXT_PUBLIC_REGION?.trim() || "not configured";

export default function WorkspaceShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const isPublicPage = pathname === "/" || pathname === "/auth" || pathname === "/models";
  const router = useRouter();
  const paletteRef = useRef<HTMLDialogElement>(null);
  const createWorkspaceRef = useRef<HTMLDialogElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const paletteTriggerRef = useRef<HTMLElement | null>(null);
  const [query, setQuery] = useState("");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [workspaceMenuOpen, setWorkspaceMenuOpen] = useState(false);
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const [workspaces, setWorkspaces] = useState<WorkspaceOption[]>([]);
  const [workspaceId, setWorkspaceId] = useState("");
  const [workspaceName, setWorkspaceName] = useState("Default Workspace");
  const [workspaceError, setWorkspaceError] = useState("");
  const [workspaceLoading, setWorkspaceLoading] = useState(true);
  const [announcementDismissed, setAnnouncementDismissed] = useState(true);
  const [theme, setTheme] = useState<"light" | "dark">("dark");
  const [availableBalance, setAvailableBalance] = useState<string | null>(null);
  const [lastRequestAt, setLastRequestAt] = useState<string | null>(null);
  const [connectionState, setConnectionState] = useState<"connecting" | "connected" | "offline">("connecting");
  const [statusError, setStatusError] = useState("");

  useEffect(() => {
    const savedTheme = window.localStorage.getItem("gateway-theme");
    const nextTheme = savedTheme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = nextTheme;
    setTheme(nextTheme);
  }, []);

  useEffect(() => {
    if (isPublicPage) return;
    setAnnouncementDismissed(
      window.localStorage.getItem("workspace-announcement-dismissed") === "1",
    );
    fetch("/v1/workspace/list", { credentials: "include" })
      .then(async (response) => {
        if (response.status === 401) return;
        if (!response.ok) throw new Error("Could not load workspaces.");
        const data = await response.json();
        const items: WorkspaceOption[] = Array.isArray(data.data) ? data.data : [];
        setWorkspaces(items);
        const saved = window.localStorage.getItem("gateway-workspace-id");
        const selected = items.find((item) => item.workspace_id === saved)
          || items.find((item) => item.is_default)
          || items[0];
        if (selected) {
          setWorkspaceId(selected.workspace_id);
          setWorkspaceName(selected.name);
          window.localStorage.setItem("gateway-workspace-id", selected.workspace_id);
        }
      })
      .catch(() => setWorkspaceError("Could not load workspaces."))
      .finally(() => setWorkspaceLoading(false));
  }, [isPublicPage]);

  useEffect(() => {
    if (isPublicPage || !workspaceId) return;
    let active = true;
    async function refreshStatus() {
      try {
        const [overviewResponse, logsResponse] = await Promise.all([
          workspaceFetch("/v1/dashboard/overview"),
          workspaceFetch("/v1/workspace/logs?page_size=1"),
        ]);
        if (overviewResponse.status === 401 || logsResponse.status === 401) {
          throw new Error("Your session expired. Sign in again.");
        }
        if (!overviewResponse.ok || !logsResponse.ok) {
          throw new Error("Workspace status could not be refreshed.");
        }
        const [overview, logs] = await Promise.all([
          overviewResponse.json(),
          logsResponse.json(),
        ]);
        const balance = overview?.balance?.available_usd;
        if (typeof balance !== "string") {
          throw new Error("The workspace balance response was invalid.");
        }
        const latest = Array.isArray(logs?.data) ? logs.data[0]?.created_at : null;
        if (latest !== null && latest !== undefined && !Number.isFinite(Date.parse(latest))) {
          throw new Error("The latest request timestamp was invalid.");
        }
        if (!active) return;
        setAvailableBalance(balance);
        setLastRequestAt(latest || null);
        setStatusError("");
        setConnectionState("connected");
      } catch (error) {
        if (!active) return;
        setStatusError(error instanceof Error ? error.message : "Workspace status could not be refreshed.");
        setConnectionState("offline");
      }
    }
    void refreshStatus();
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshStatus();
    }, 15_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [isPublicPage, workspaceId]);

  const openPalette = useCallback((trigger?: HTMLElement) => {
    if (paletteRef.current?.open) {
      searchRef.current?.focus();
      return;
    }
    paletteTriggerRef.current = trigger || document.activeElement as HTMLElement;
    paletteRef.current?.showModal();
    setQuery("");
    window.setTimeout(() => searchRef.current?.focus(), 0);
  }, []);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        openPalette();
      }
      if (event.key === "Escape") {
        setSidebarOpen(false);
        setWorkspaceMenuOpen(false);
        setAccountMenuOpen(false);
      }
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [openPalette]);

  const destinations = useMemo(() => {
    const allLinks = [...productLinks, ...workspaceLinks];
    const needle = query.trim().toLowerCase();
    return allLinks.filter((item) => !needle || item.label.toLowerCase().includes(needle) || item.href.includes(needle));
  }, [query]);

  if (pathname === "/auth") {
    return <main className="auth-container">{children}</main>;
  }
  if (pathname === "/") {
    return <>{children}</>;
  }
  if (pathname === "/models") {
    const brandName = process.env.NEXT_PUBLIC_BRAND_NAME?.trim() || "Gateway";
    return (
      <div className="public-models-site">
        <a className="landing-skip" href="#model-catalog-main">Skip to model catalog</a>
        <header className="landing-nav">
          <div className="landing-nav-inner">
            <Link className="landing-brand" href="/" aria-label={`${brandName} home`}>
              <span className="landing-brand-mark" aria-hidden="true">G</span>
              <span>{brandName}</span>
            </Link>
            <nav aria-label="Main navigation">
              <Link href="/models" aria-current="page">Models</Link>
              <Link href="/docs">Docs</Link>
              <Link href="/playground">Chat</Link>
            </nav>
            <div className="landing-nav-actions">
              <Link className="landing-signin" href="/auth">Sign in</Link>
              <Link className="btn" href="/auth">Create account</Link>
            </div>
          </div>
        </header>
        <main id="model-catalog-main" className="container public-catalog-container">{children}</main>
      </div>
    );
  }
  const brandName = process.env.NEXT_PUBLIC_BRAND_NAME?.trim() || "Gateway";
  const requestAge = lastRequestAt ? formatRequestAge(lastRequestAt) : "No requests";

  function dismissAnnouncement() {
    setAnnouncementDismissed(true);
    window.localStorage.setItem("workspace-announcement-dismissed", "1");
  }

  function toggleTheme() {
    const nextTheme = theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = nextTheme;
    window.localStorage.setItem("gateway-theme", nextTheme);
    setTheme(nextTheme);
  }

  function navigateFromPalette(href: string) {
    paletteRef.current?.close();
    router.push(href);
  }

  function chooseWorkspace(item: WorkspaceOption) {
    setWorkspaceMenuOpen(false);
    setWorkspaceId(item.workspace_id);
    setWorkspaceName(item.name);
    window.localStorage.setItem("gateway-workspace-id", item.workspace_id);
    window.location.reload();
  }

  async function createWorkspace(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = String(form.get("name") || "").trim();
    setWorkspaceError("");
    const response = await fetch("/v1/workspace/create", {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    const data = await response.json();
    if (!response.ok) {
      setWorkspaceError(data?.error?.message || "Could not create workspace.");
      return;
    }
    const created = data as WorkspaceOption;
    window.localStorage.setItem("gateway-workspace-id", created.workspace_id);
    createWorkspaceRef.current?.close();
    window.location.reload();
  }

  return (
    <div className="workspace-app">
      <a className="skip-link" href="#workspace-main">Skip to content</a>
      {announcementText && !announcementDismissed && (
        <div className="workspace-announcement" role="status">
          <p>{announcementText}</p>
          <button type="button" className="icon-button" aria-label="Dismiss announcement" onClick={dismissAnnouncement}>×</button>
        </div>
      )}
      <header className="workspace-topbar">
        <Link className="workspace-brand" href="/dashboard" aria-label={`${brandName} home`}>
          <span className="workspace-brand-mark" aria-hidden="true"><i /></span>
          <span>{brandName}</span>
        </Link>
        <div className="workspace-switcher-wrap">
          <button
            type="button"
            className="account-switcher"
            aria-expanded={accountMenuOpen}
            aria-controls="account-switcher-details"
            onClick={() => setAccountMenuOpen((open) => !open)}
          >
            <span className="workspace-avatar" aria-hidden="true">P</span>
            <span>Personal</span>
            <span aria-hidden="true">⌄</span>
          </button>
          {accountMenuOpen && (
            <div id="account-switcher-details" className="workspace-switcher-popover" role="group" aria-label="Account">
              <strong>Personal account</strong>
              <p>Credits and billing stay on this account.</p>
              <Link href="/credits" onClick={() => setAccountMenuOpen(false)}>View credits</Link>
            </div>
          )}
        </div>
        <div className="workspace-switcher-wrap">
          <button
            type="button"
            className="workspace-switcher"
            aria-expanded={workspaceMenuOpen}
            aria-controls="workspace-switcher-details"
            onClick={() => setWorkspaceMenuOpen((open) => !open)}
            disabled={workspaceLoading}
          >
            <span>{workspaceName}</span>
            <span aria-hidden="true">⌄</span>
          </button>
          {workspaceMenuOpen && (
            <div id="workspace-switcher-details" className="workspace-switcher-popover workspace-options" role="listbox" aria-label="Workspaces">
              {workspaces.map((item) => (
                <button
                  type="button"
                  role="option"
                  aria-selected={item.workspace_id === workspaceId}
                  key={item.workspace_id}
                  onClick={() => chooseWorkspace(item)}
                >
                  <span>{item.name}</span>
                  <small>{item.role}</small>
                </button>
              ))}
              {workspaceError && <p role="alert">{workspaceError}</p>}
              <button type="button" className="create-workspace-option" onClick={() => {
                setWorkspaceMenuOpen(false);
                setWorkspaceError("");
                createWorkspaceRef.current?.showModal();
              }}>New workspace</button>
            </div>
          )}
        </div>
        <div className="topbar-balance" aria-live="polite" title={statusError || "Available workspace balance"}>
          <span>AVAILABLE</span>
          <strong>{availableBalance === null ? (connectionState === "offline" ? "Unavailable" : "—") : `$${availableBalance}`}</strong>
        </div>
        <button
          type="button"
          className="global-search"
          onClick={(event) => openPalette(event.currentTarget)}
          aria-label="Search pages"
        >
          <span aria-hidden="true">⌕</span>
          <span>Search</span>
          <kbd>⌘ K</kbd>
        </button>
        <button
          type="button"
          className="theme-toggle"
          aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
          aria-pressed={theme === "dark"}
          onClick={toggleTheme}
        >
          {theme === "light" ? "Dark" : "Light"}
        </button>
        <AccountMenu />
        <button
          type="button"
          className="mobile-menu-button"
          aria-label={sidebarOpen ? "Close workspace navigation" : "Open workspace navigation"}
          aria-expanded={sidebarOpen}
          aria-controls="workspace-sidebar"
          onClick={() => setSidebarOpen((open) => !open)}
        >
          <span aria-hidden="true">{sidebarOpen ? "×" : "☰"}</span>
        </button>
      </header>

      <div className="workspace-frame">
        {sidebarOpen && <button className="sidebar-backdrop" aria-label="Close navigation" onClick={() => setSidebarOpen(false)} />}
        <aside id="workspace-sidebar" className={`workspace-sidebar ${sidebarOpen ? "is-open" : ""}`}>
          <div className="sidebar-workspace-name">
            <span className="sidebar-workspace-dot" aria-hidden="true" />
            <span>{workspaceName}</span>
          </div>
          <Link className="back-to-account" href="/dashboard">
            <span aria-hidden="true">←</span>
            <span>Back to Account</span>
          </Link>
          <nav aria-label="Product">
            <p className="sidebar-label">PRODUCT</p>
            {productLinks.map(({ href, label }) => (
              <Link
                key={href}
                href={href}
                className="workspace-nav-link"
                aria-current={pathname === href ? "page" : undefined}
                onClick={() => setSidebarOpen(false)}
              >
                <WorkspaceIcon label={label} />
                <span>{label}</span>
              </Link>
            ))}
          </nav>
          <nav aria-label="Tools">
            <p className="sidebar-label">TOOLS</p>
            {workspaceLinks.map(({ href, label, badge }) => (
              <Link
                key={href}
                href={href}
                className="workspace-nav-link"
                aria-current={pathname === href ? "page" : undefined}
                onClick={() => setSidebarOpen(false)}
              >
                <WorkspaceIcon label={label} />
                <span>{label}</span>
                {badge && <span className="workspace-beta">{badge}</span>}
              </Link>
            ))}
          </nav>
          <div className="sidebar-footer">
            <span>{brandName} workspace</span>
          </div>
        </aside>

        <main className="workspace-main" id="workspace-main">
          <div className="container workspace-content">{children}</div>
        </main>
      </div>
      <footer className="workspace-statusbar" aria-label="Workspace status">
        <span className={`status-connection ${connectionState}`} aria-label={statusError || `Connection ${connectionState}`}>
          <i aria-hidden="true" />{connectionState === "connecting" ? "Connecting" : connectionState === "connected" ? "Connected" : "Offline"}
        </span>
        <span>ENV {process.env.NODE_ENV === "production" ? "PROD" : "DEV"}</span>
        <span>REGION {deploymentRegion}</span>
        <span>LAST REQUEST {requestAge}</span>
        <span>v{packageInfo.version}</span>
        <span className="status-shortcuts">⌘K · J/K · ?</span>
        {statusError && <span className="status-error" role="alert" title={statusError}>{statusError}</span>}
      </footer>

      <dialog
        ref={paletteRef}
        className="command-palette"
        aria-label="Search workspace"
        onClose={() => {
          setQuery("");
          paletteTriggerRef.current?.focus();
        }}
        onClick={(event) => {
          if (event.target === paletteRef.current) paletteRef.current?.close();
        }}
      >
        <div className="command-search">
          <span aria-hidden="true">⌕</span>
          <input
            ref={searchRef}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search pages and tools..."
            aria-label="Search pages and tools"
          />
          <kbd>ESC</kbd>
        </div>
        <p className="command-section-label">PAGES</p>
        <div className="command-results">
          {destinations.length ? destinations.map(({ href, label }) => (
            <button type="button" key={`${href}-${label}`} onClick={() => navigateFromPalette(href)}>
              <WorkspaceIcon label={label} />
              <span>{label}</span>
              <span aria-hidden="true">↵</span>
            </button>
          )) : <p className="command-empty">No matching pages.</p>}
        </div>
      </dialog>
      <dialog ref={createWorkspaceRef} className="dialog create-workspace-dialog" aria-label="Create workspace">
        <form onSubmit={(event) => void createWorkspace(event)}>
          <h2>Create workspace</h2>
          <label>Workspace name
            <input className="input" name="name" required maxLength={80} />
          </label>
          {workspaceError && <p role="alert" className="notice-error">{workspaceError}</p>}
          <div className="dialog-actions">
            <button type="button" className="btn btn-secondary" onClick={() => createWorkspaceRef.current?.close()}>Cancel</button>
            <button type="submit" className="btn">Create workspace</button>
          </div>
        </form>
      </dialog>
    </div>
  );
}

function WorkspaceIcon({ label }: { label: string }) {
  const paths: Record<string, React.ReactNode> = {
    Overview: <><rect x="3" y="3" width="8" height="8" /><rect x="13" y="3" width="8" height="5" /><rect x="13" y="10" width="8" height="11" /><rect x="3" y="13" width="8" height="8" /></>,
    Activity: <path d="M3 12h4l2-7 4 14 2-7h6" />,
    Logs: <path d="M5 6h14M5 12h14M5 18h14" />,
    Keys: <><circle cx="8" cy="12" r="3" /><path d="M11 12h10m-3 0v3m-3-3v2" /></>,
    Files: <><path d="M5 3h9l5 5v13H5z" /><path d="M14 3v5h5" /></>,
    Guardrails: <><path d="M12 3 20 6v5c0 5-3 8-8 10-5-2-8-5-8-10V6z" /><path d="m9 12 2 2 4-4" /></>,
    BYOK: <><rect x="4" y="10" width="16" height="11" rx="2" /><path d="M8 10V7a4 4 0 0 1 8 0v3" /></>,
    Routing: <path d="M4 7h12l-3-3m3 3-3 3M20 17H8l3-3m-3 3 3 3" />,
    Presets: <path d="M5 5h14M5 12h14M5 19h8" />,
    Tools: <path d="m14 7 3-3 3 3-3 3m-3-3-8 8a3 3 0 0 0 4 4l8-8" />,
    Observability: <><path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z" /><circle cx="12" cy="12" r="3" /></>,
    Classifiers: <><path d="M4 5h16M4 12h10M4 19h7" /><circle cx="18" cy="12" r="2" /></>,
    Settings: <><circle cx="12" cy="12" r="3" /><path d="m19 13 2 1-2 4-2-1-2 1v2H9v-2l-2-1-2 1-2-4 2-1v-2l-2-1 2-4 2 1 2-1V4h6v2l2 1 2-1 2 4-2 1z" /></>,
    Models: <><path d="m12 3 9 5-9 5-9-5z" /><path d="m3 12 9 5 9-5M3 16l9 5 9-5" /></>,
    Docs: <><path d="M5 3h10l4 4v14H5z" /><path d="M15 3v5h4M8 12h8M8 16h8" /></>,
    Chat: <><path d="M4 5h16v12H9l-5 4z" /><path d="M8 9h8M8 13h5" /></>,
    Dashboard: <><rect x="3" y="3" width="8" height="8" /><rect x="13" y="3" width="8" height="5" /><rect x="13" y="10" width="8" height="11" /><rect x="3" y="13" width="8" height="8" /></>,
    Credits: <><circle cx="12" cy="12" r="9" /><path d="M15 8.5c-.7-.7-1.6-1-3-1-1.7 0-3 .8-3 2s1.3 2 3 2 3 .8 3 2-1.3 2-3 2c-1.3 0-2.3-.4-3-1.1M12 5.5v13" /></>,
  };
  return <svg className="workspace-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[label] || <circle cx="12" cy="12" r="8" />}</svg>;
}

function formatRequestAge(value: string): string {
  const elapsedSeconds = Math.max(0, Math.floor((Date.now() - Date.parse(value)) / 1000));
  if (elapsedSeconds < 60) return `${elapsedSeconds}s ago`;
  if (elapsedSeconds < 3600) return `${Math.floor(elapsedSeconds / 60)}m ago`;
  if (elapsedSeconds < 86400) return `${Math.floor(elapsedSeconds / 3600)}h ago`;
  return `${Math.floor(elapsedSeconds / 86400)}d ago`;
}
