import { Suspense } from "react";
import { Dashboard } from "@/san_components/SanDashboard";

export default function Home() {
  return (
    <Suspense
      fallback={
        <div className="flex h-dvh items-center justify-center bg-zinc-950">
          <p className="animate-pulse font-mono text-xs tracking-widest text-zinc-500">
            LOADING VECTOR…
          </p>
        </div>
      }
    >
      <Dashboard />
    </Suspense>
  );
}
