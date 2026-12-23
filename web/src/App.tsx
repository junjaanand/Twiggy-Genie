import { useEffect, useState } from "react";

export default function App() {
  const [status, setStatus] = useState<"waking" | "online" | "error">("waking");

  useEffect(() => {
    fetch("/health")
      .then((res) => (res.ok ? setStatus("online") : setStatus("error")))
      .catch(() => setStatus("error"));
  }, []);

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      <header className="border-b border-slate-200 bg-white px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="font-semibold text-lg tracking-tight text-slate-900">
            Twiggy Genie
          </span>
          <span className="text-xs px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-600">
            MCP + Commerce API
          </span>
        </div>
        <span
          className={`text-xs font-medium px-2.5 py-1 rounded-full ${
            status === "online"
              ? "bg-emerald-50 text-emerald-700"
              : status === "waking"
                ? "bg-amber-50 text-amber-700"
                : "bg-rose-50 text-rose-700"
          }`}
        >
          {status === "online"
            ? "Server online"
            : status === "waking"
              ? "Waking up server..."
              : "Health check failed"}
        </span>
      </header>

      <main className="flex-1 max-w-4xl w-full mx-auto px-6 py-12">
        <div className="rounded-xl border border-slate-200 bg-white p-8 shadow-sm">
          <h1 className="text-2xl font-semibold text-slate-900 mb-2">
            Twiggy Genie is live
          </h1>
          <p className="text-slate-600 text-sm leading-relaxed mb-6">
            Backend skeleton and token-protected Streamable HTTP MCP server are
            running at <code className="bg-slate-100 px-1.5 py-0.5 rounded">/mcp</code>.
            Full chat, live cart, and order tracking UI arrive in Day 2.
          </p>
          <div className="grid sm:grid-cols-2 gap-4 text-sm">
            <div className="rounded-lg border border-slate-200 p-4">
              <div className="font-medium text-slate-900 mb-1">Health Endpoint</div>
              <code className="text-xs text-slate-600">GET /health</code>
            </div>
            <div className="rounded-lg border border-slate-200 p-4">
              <div className="font-medium text-slate-900 mb-1">MCP Endpoint</div>
              <code className="text-xs text-slate-600">POST /mcp (Bearer token)</code>
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
