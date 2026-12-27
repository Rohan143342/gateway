"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const links = [
  { href: "/dashboard", label: "Overview" },
  { href: "/keys", label: "Keys" },
  { href: "/logs", label: "Logs" },
  { href: "/credits", label: "Credits" },
  { href: "/docs", label: "Docs" },
];

export default function PrimaryNav() {
  const pathname = usePathname();
  const activePath = pathname === "/models" ? "/docs" : pathname;

  return (
    <nav className="app-nav-links" aria-label="Primary">
      {links.map(({ href, label }) => (
        <Link key={href} href={href} aria-current={activePath === href ? "page" : undefined}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
