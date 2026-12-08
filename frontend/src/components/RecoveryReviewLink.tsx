import { ShieldCheck } from "lucide-react";

export function RecoveryReviewLink({ enabled }: { enabled: boolean }) {
  if (!enabled) return null;
  // This review screen is served by Django, so use full navigation rather than
  // sending it through the console's client-side routes.
  return (
    <a className="nav-item" href="/console/side-effects/">
      <ShieldCheck size={21} strokeWidth={1.6} aria-hidden="true" />
      <span>External operations</span>
    </a>
  );
}
