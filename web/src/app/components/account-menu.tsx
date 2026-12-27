"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";

export default function AccountMenu() {
  const router = useRouter();
  const [error, setError] = useState("");

  async function signOut() {
    setError("");
    const response = await fetch("/v1/auth/logout", { method: "POST", credentials: "include" });
    if (!response.ok) {
      setError("Sign out failed.");
      return;
    }
    router.push("/auth");
  }

  return (
    <details className="account-menu">
      <summary>Account</summary>
      <div className="account-menu-panel">
        <Link href="/settings">Settings</Link>
        <button type="button" onClick={() => void signOut()}>Sign out</button>
        {error && <span role="alert">{error}</span>}
      </div>
    </details>
  );
}
