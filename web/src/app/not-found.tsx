import Link from "next/link";

export default function NotFound() {
  return (
    <main className="not-found-page">
      <span className="tape-brand-mark" aria-hidden="true">T</span>
      <p className="eyebrow-label">404 / NO RECORD</p>
      <h1>This path has no record.</h1>
      <p>Check the address, or return to the product.</p>
      <div className="action-row">
        <Link className="btn" href="/">Home</Link>
        <Link className="button-link" href="/dashboard">Workspace overview</Link>
      </div>
    </main>
  );
}
