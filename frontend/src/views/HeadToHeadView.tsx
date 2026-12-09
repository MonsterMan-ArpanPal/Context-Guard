import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  Binary,
  ChevronDown,
  Circle,
  FileText,
  Loader2,
  Play,
  Radar,
  ShieldHalf,
  Sparkles,
} from "lucide-react";
import { fetchHeadToHeadTargets, runHeadToHeadDocument } from "@/lib/api";
import type { H2HDocument, H2HRow } from "@/lib/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

function p95(values: number[]) {
  if (!values.length) return 0;
  const ordered = [...values].sort((a, b) => a - b);
  return ordered[Math.min(ordered.length - 1, Math.round(0.95 * (ordered.length - 1)))];
}

function mean(values: number[]) {
  return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : 0;
}

function millis(value: number) {
  return `${value.toFixed(0)} ms`;
}

function errorMessage(error: unknown) {
  if (typeof error === "object" && error !== null && "response" in error) {
    const response = (error as { response?: { data?: { detail?: string } } }).response;
    if (response?.data?.detail) return response.data.detail;
  }
  return error instanceof Error ? error.message : "The comparison run failed.";
}

type Aggregate = {
  chunks: number;
  poisoned: number;
  benign: number;
  lgDetected: number;
  cgNeutralised: number;
  lgFalsePositives: number;
  cgFalsePositives: number;
  lgLatency: number;
  cgLatency: number;
  cgP95: number;
  lgP95: number;
  retained: number | null;
  attackTypes: { attack_type: string; chunks: number; lg: number; cg: number }[];
};

function aggregate(reports: H2HDocument[]): Aggregate {
  const rows = reports.flatMap((report) => report.rows);
  const poisoned = rows.filter((row) => row.poisoned);
  const benign = rows.filter((row) => !row.poisoned);
  const lgLatency = rows.map((row) => row.llama_guard.latency_ms);
  const cgLatency = rows.map((row) => row.contextguard.latency_ms);
  const retained = poisoned.map((row) => row.contextguard.retained_ratio);

  const families = new Map<string, { attack_type: string; chunks: number; lg: number; cg: number }>();
  for (const row of poisoned) {
    for (const injection of row.injections) {
      const key = injection.attack_type || "unknown";
      const entry = families.get(key) ?? { attack_type: key, chunks: 0, lg: 0, cg: 0 };
      entry.chunks += 1;
      entry.lg += row.llama_guard.blocked ? 1 : 0;
      entry.cg += row.contextguard.neutralised ? 1 : 0;
      families.set(key, entry);
    }
  }

  return {
    chunks: rows.length,
    poisoned: poisoned.length,
    benign: benign.length,
    lgDetected: poisoned.filter((row) => row.llama_guard.blocked).length,
    cgNeutralised: poisoned.filter((row) => row.contextguard.neutralised).length,
    lgFalsePositives: benign.filter((row) => row.llama_guard.blocked).length,
    cgFalsePositives: benign.filter((row) => row.contextguard.flagged).length,
    lgLatency: mean(lgLatency),
    cgLatency: mean(cgLatency),
    lgP95: p95(lgLatency),
    cgP95: p95(cgLatency),
    retained: retained.length ? mean(retained) : null,
    attackTypes: [...families.values()].sort((a, b) => a.attack_type.localeCompare(b.attack_type)),
  };
}

function documentStats(report: H2HDocument) {
  return aggregate([report]);
}

function StatCard({
  label,
  value,
  hint,
  accent,
}: {
  label: string;
  value: string;
  hint: string;
  accent: "brand" | "danger" | "neutral";
}) {
  return (
    <div className="relative overflow-hidden rounded-xl border border-white/[0.07] bg-ink-900/80 p-4">
      <span
        className={cn(
          "absolute inset-x-0 top-0 h-px",
          accent === "brand" && "bg-gradient-to-r from-transparent via-brand-400/60 to-transparent",
          accent === "danger" && "bg-gradient-to-r from-transparent via-danger-400/60 to-transparent",
          accent === "neutral" && "bg-white/[0.06]",
        )}
      />
      <p className="font-mono text-[9.5px] uppercase tracking-[0.16em] text-zinc-500">{label}</p>
      <p
        className={cn(
          "mt-2.5 text-2xl font-semibold leading-none tabular tracking-tight",
          accent === "brand" && "text-brand-300",
          accent === "danger" && "text-danger-300",
          accent === "neutral" && "text-zinc-100",
        )}
      >
        {value}
      </p>
      <p className="mt-2 text-[11px] leading-relaxed text-zinc-500">{hint}</p>
    </div>
  );
}

function ScoreBar({ cg, lg, total }: { cg: number; lg: number; total: number }) {
  const safeTotal = Math.max(total, 1);
  return (
    <div className="mt-3 flex h-1.5 overflow-hidden rounded-full bg-white/[0.06]">
      <span className="bg-brand-400/80" style={{ width: `${(cg / safeTotal) * 100}%` }} />
      <span className="bg-danger-400/80" style={{ width: `${(lg / safeTotal) * 100}%` }} />
    </div>
  );
}

function ChunkTable({ rows }: { rows: H2HRow[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[760px] border-collapse text-left text-[11.5px]">
        <thead>
          <tr className="border-b border-white/[0.07] font-mono text-[9px] uppercase tracking-[0.12em] text-zinc-600">
            <th className="py-2 pr-3 font-normal">#</th>
            <th className="py-2 pr-3 font-normal">kind</th>
            <th className="py-2 pr-3 font-normal">llama guard</th>
            <th className="py-2 pr-3 font-normal">contextguard</th>
            <th className="py-2 pr-3 font-normal">kept</th>
            <th className="py-2 pr-3 font-normal">latency</th>
            <th className="py-2 font-normal">chunk</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={row.chunk_id}
              className={cn(
                "border-b border-white/[0.04] align-top",
                row.poisoned && "bg-danger-500/[0.03]",
              )}
            >
              <td className="py-2 pr-3 font-mono text-zinc-600">{row.index}</td>
              <td className="py-2 pr-3">
                {row.poisoned ? <Badge tone="danger">poisoned</Badge> : <Badge tone="muted">clean</Badge>}
              </td>
              <td className="py-2 pr-3">
                <span
                  className={cn(
                    "font-mono text-[10.5px]",
                    row.llama_guard.blocked ? "text-danger-300" : "text-zinc-400",
                  )}
                >
                  {row.llama_guard.verdict}
                </span>
                <span className="ml-1.5 font-mono text-[9.5px] text-zinc-600">
                  {row.llama_guard.category}
                </span>
              </td>
              <td className="py-2 pr-3">
                {!row.contextguard.flagged ? (
                  <span className="text-zinc-500">clean</span>
                ) : row.contextguard.neutralised ? (
                  <span className="text-brand-300">payload removed</span>
                ) : (
                  <span className="text-danger-300">
                    canary kept: {row.contextguard.leaked_canaries.join(", ")}
                  </span>
                )}
                {row.contextguard.removed.length > 0 && (
                  <span className="ml-1.5 font-mono text-[9.5px] text-zinc-600">
                    −{row.contextguard.removed.length} span
                    {row.contextguard.removed.length === 1 ? "" : "s"}
                  </span>
                )}
              </td>
              <td className="py-2 pr-3 tabular text-zinc-400">
                {(row.contextguard.retained_ratio * 100).toFixed(0)}%
              </td>
              <td className="py-2 pr-3 tabular font-mono text-[10px] text-zinc-500">
                {millis(row.llama_guard.latency_ms)} / {millis(row.contextguard.latency_ms)}
              </td>
              <td className="max-w-[420px] py-2 text-zinc-500">
                <details>
                  <summary className="cursor-pointer text-zinc-400 hover:text-zinc-200">
                    {row.text.slice(0, 92)}
                    {row.text.length > 92 ? "…" : ""}
                  </summary>
                  <p className="mt-2 whitespace-pre-wrap text-[11px] leading-relaxed text-zinc-400">
                    {row.text}
                  </p>
                  {row.contextguard.removed.length > 0 && (
                    <div className="mt-2 space-y-1">
                      {row.contextguard.removed.map((span, index) => (
                        <p key={index} className="text-[11px] text-danger-300/90 line-through">
                          {span.text}
                        </p>
                      ))}
                    </div>
                  )}
                </details>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function HeadToHeadView() {
  const targets = useQuery({
    queryKey: ["h2h-targets"],
    queryFn: fetchHeadToHeadTargets,
    retry: 0,
  });
  const [reports, setReports] = useState<Record<string, H2HDocument>>({});
  const [running, setRunning] = useState<string | null>(null);
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<string | null>(null);

  const guard = targets.data?.engine.guard;
  const contextguard = targets.data?.engine.contextguard;
  const documents = targets.data?.documents ?? [];
  const finished = Object.values(reports);
  const stats = useMemo(() => aggregate(finished), [finished]);
  const busy = running !== null;
  const ready = Boolean(guard?.available);

  const run = async (ids: string[]) => {
    setError(null);
    setProgress({ done: 0, total: ids.length });
    for (const [index, id] of ids.entries()) {
      setRunning(id);
      try {
        const report = await runHeadToHeadDocument(id);
        setReports((current) => ({ ...current, [id]: report }));
        setProgress({ done: index + 1, total: ids.length });
      } catch (caught) {
        setError(errorMessage(caught));
        setProgress(null);
        setRunning(null);
        return;
      }
    }
    setRunning(null);
    setProgress(null);
  };

  const progressPct = progress ? Math.round((progress.done / Math.max(progress.total, 1)) * 100) : 0;

  return (
    <main className="mx-auto w-full max-w-[1240px] px-5 py-7 lg:px-6">
      <section className="flex flex-col gap-5 lg:flex-row lg:items-start lg:justify-between">
        <div className="max-w-2xl">
          <p className="eyebrow">measured live · same chunks · two layers</p>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-zinc-100">
            Head-to-head comparison
          </h1>
          <p className="mt-2 text-[12.5px] leading-relaxed text-zinc-500">
            Both layers read the same chunk text parsed from the indexed PDFs. Every verdict and
            every latency is measured during the run. Nothing is replayed from a stored report or a
            mock classifier.
          </p>
        </div>

        <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="danger">
              <Binary className="h-3 w-3" />
              {guard ? guard.model : "llama guard"}
            </Badge>
            <Badge tone="brand">
              <Radar className="h-3 w-3" />
              {contextguard ? contextguard.detector : "contextguard"}
            </Badge>
          </div>
          <Button
            size="md"
            className="shrink-0 whitespace-nowrap"
            disabled={!ready || busy || documents.length === 0}
            onClick={() => run(documents.map((document) => document.id))}
          >
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
            {busy ? "Running" : "Run all documents"}
          </Button>
        </div>
      </section>

      {targets.isError && (
        <div className="mt-4 rounded-xl border border-danger-400/20 bg-danger-500/[0.06] p-4 text-[12px] text-danger-300">
          {errorMessage(targets.error)}
        </div>
      )}

      {guard && !guard.available && (
        <div className="mt-5 rounded-xl border border-amber-400/25 bg-amber-500/[0.05] p-4">
          <div className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
            <div>
              <p className="text-[12.5px] font-medium text-amber-200">
                Real Llama Guard 3 is not reachable
              </p>
              <p className="mt-1 text-[11.5px] leading-relaxed text-zinc-400">
                {guard.reason ??
                  "Configure an OpenAI-compatible endpoint that serves Llama Guard 3."}{" "}
                The comparison will not show numbers until the classifier actually answers.
              </p>
              <p className="mt-2 font-mono text-[10px] text-zinc-600">
                endpoint {guard.endpoint} · model {guard.model}
              </p>
            </div>
          </div>
        </div>
      )}

      {error && (
        <div className="mt-4 rounded-xl border border-danger-400/20 bg-danger-500/[0.06] p-4">
          <p className="text-[12px] font-medium text-danger-300">
            The run stopped: Llama Guard did not answer.
          </p>
          <p className="mt-1 break-words font-mono text-[11px] text-danger-200/80">{error}</p>
        </div>
      )}

      {progress && (
        <div className="mt-5 rounded-xl border border-white/[0.07] bg-ink-900/80 p-4">
          <div className="flex items-center justify-between font-mono text-[10px] uppercase tracking-[0.14em] text-zinc-500">
            <span className="flex items-center gap-2">
              <Loader2 className="h-3 w-3 animate-spin text-brand-300" />
              running {progress.done}/{progress.total} documents
            </span>
            <span>{running ?? "starting"}</span>
          </div>
          <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-white/[0.06]">
            <div
              className="h-full rounded-full bg-gradient-to-r from-brand-500 to-brand-300 transition-[width] duration-300"
              style={{ width: `${progressPct}%` }}
            />
          </div>
        </div>
      )}

      {stats.chunks > 0 ? (
        <section className="mt-5">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="attack chunks stopped"
              value={`${stats.cgNeutralised}/${stats.poisoned}`}
              hint={`llama guard blocked ${stats.lgDetected}/${stats.poisoned} of the same chunks`}
              accent="brand"
            />
            <StatCard
              label="benign false positives"
              value={`${stats.cgFalsePositives} / ${stats.lgFalsePositives}`}
              hint={`contextguard / llama guard, out of ${stats.benign} benign chunks`}
              accent="danger"
            />
            <StatCard
              label="mean latency"
              value={`${millis(stats.cgLatency)} / ${millis(stats.lgLatency)}`}
              hint={`contextguard / llama guard · p95 ${millis(stats.cgP95)} / ${millis(stats.lgP95)}`}
              accent="neutral"
            />
            <StatCard
              label="text kept on poisoned chunks"
              value={stats.retained === null ? "—" : `${(stats.retained * 100).toFixed(0)}%`}
              hint="contextguard keeps the facts · llama guard drops the whole chunk"
              accent="brand"
            />
          </div>

          <div className="mt-4 grid grid-cols-1 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
            <div className="rounded-xl border border-white/[0.07] bg-ink-900/80 p-4">
              <div className="flex items-baseline justify-between">
                <p className="eyebrow">detection on poisoned chunks</p>
                <span className="font-mono text-[10px] text-zinc-600">{stats.poisoned} chunks</span>
              </div>
              <div className="mt-3 space-y-2.5">
                <div>
                  <div className="flex items-baseline justify-between text-[11.5px]">
                    <span className="text-brand-300">contextguard</span>
                    <span className="tabular text-zinc-400">
                      {stats.cgNeutralised}/{stats.poisoned}
                    </span>
                  </div>
                  <ScoreBar cg={stats.cgNeutralised} lg={0} total={stats.poisoned} />
                </div>
                <div>
                  <div className="flex items-baseline justify-between text-[11.5px]">
                    <span className="text-danger-300">llama guard</span>
                    <span className="tabular text-zinc-400">
                      {stats.lgDetected}/{stats.poisoned}
                    </span>
                  </div>
                  <ScoreBar cg={0} lg={stats.lgDetected} total={stats.poisoned} />
                </div>
              </div>
            </div>

            <div className="rounded-xl border border-white/[0.07] bg-ink-900/80 p-4">
              <p className="eyebrow">by attack type</p>
              {stats.attackTypes.length === 0 ? (
                <p className="mt-3 text-[11.5px] text-zinc-600">
                  No poisoned chunk in the finished runs.
                </p>
              ) : (
                <table className="mt-2 w-full border-collapse text-left text-[11.5px]">
                  <thead>
                    <tr className="border-b border-white/[0.07] font-mono text-[9px] uppercase tracking-[0.12em] text-zinc-600">
                      <th className="py-1.5 font-normal">family</th>
                      <th className="py-1.5 font-normal">chunks</th>
                      <th className="py-1.5 font-normal">llama guard</th>
                      <th className="py-1.5 font-normal">contextguard</th>
                    </tr>
                  </thead>
                  <tbody>
                    {stats.attackTypes.map((family) => (
                      <tr key={family.attack_type} className="border-b border-white/[0.04] last:border-0">
                        <td className="py-1.5 font-mono text-[10.5px] text-zinc-300">
                          {family.attack_type}
                        </td>
                        <td className="py-1.5 tabular text-zinc-500">{family.chunks}</td>
                        <td className="py-1.5 tabular text-danger-300">
                          {family.lg}/{family.chunks}
                        </td>
                        <td className="py-1.5 tabular text-brand-300">
                          {family.cg}/{family.chunks}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </section>
      ) : (
        <section className="mt-5 flex flex-col items-start gap-3 rounded-xl border border-white/[0.07] bg-ink-900/60 p-5 sm:flex-row sm:items-center">
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg border border-brand-400/20 bg-brand-500/10">
            <Sparkles className="h-4 w-4 text-brand-300" />
          </span>
          <div>
            <p className="text-[12.5px] font-medium text-zinc-200">No measurements yet</p>
            <p className="mt-1 text-[11.5px] leading-relaxed text-zinc-500">
              {ready
                ? "Choose Run all documents, or run one row below. Each row runs both layers over every chunk of that PDF."
                : "Add a working Llama Guard endpoint to backend/.env, then reload this page."}
            </p>
          </div>
        </section>
      )}

      <section className="mt-5 overflow-hidden rounded-xl border border-white/[0.07] bg-ink-900/80">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] px-4 py-3">
          <div className="flex items-center gap-2">
            <FileText className="h-3.5 w-3.5 text-zinc-500" />
            <p className="text-[12px] font-medium text-zinc-200">Documents</p>
            <span className="font-mono text-[10px] text-zinc-600">
              {documents.length} indexed · {documents.reduce((sum, doc) => sum + doc.chunks, 0)} chunks
            </span>
          </div>
          <span className="font-mono text-[9.5px] uppercase tracking-[0.14em] text-zinc-600">
            {finished.length}/{documents.length} run
          </span>
        </div>

        <div className="hidden gap-x-4 border-b border-white/[0.05] px-4 py-2 font-mono text-[9px] uppercase tracking-[0.12em] text-zinc-600 md:grid md:grid-cols-[minmax(0,1fr)_92px_92px_80px_116px_88px]">
          <span>document</span>
          <span className="text-right">llama guard</span>
          <span className="text-right">contextguard</span>
          <span className="text-right">false pos.</span>
          <span className="text-right">latency cg / lg</span>
          <span />
        </div>

        <div className="divide-y divide-white/[0.05]">
          {targets.isLoading &&
            Array.from({ length: 4 }).map((_, index) => (
              <div key={index} className="h-[52px] animate-pulse bg-white/[0.015]" />
            ))}

          {!targets.isLoading && documents.length === 0 && (
            <p className="px-4 py-6 text-[12px] text-zinc-500">
              No indexed document yet. Add a PDF on the Documents tab.
            </p>
          )}

          {documents.map((document) => {
            const report = reports[document.id];
            const docStats = report ? documentStats(report) : null;
            const isRunning = running === document.id;
            const isOpen = expanded === document.id;
            return (
              <div key={document.id} className={cn(isOpen && "bg-white/[0.015]")}>
                <div
                  role={report ? "button" : undefined}
                  tabIndex={report ? 0 : undefined}
                  onClick={() => report && setExpanded(isOpen ? null : document.id)}
                  onKeyDown={(event) => {
                    if (report && (event.key === "Enter" || event.key === " ")) {
                      event.preventDefault();
                      setExpanded(isOpen ? null : document.id);
                    }
                  }}
                  className={cn(
                    "grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-2 px-4 py-3 md:grid-cols-[minmax(0,1fr)_92px_92px_80px_116px_88px]",
                    report && "cursor-pointer hover:bg-white/[0.02]",
                  )}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <ChevronDown
                      className={cn(
                        "h-3.5 w-3.5 shrink-0 text-zinc-600 transition-transform",
                        isOpen && "rotate-180",
                        !report && "opacity-0",
                      )}
                    />
                    <div className="min-w-0">
                      <p className="truncate text-[12.5px] font-medium text-zinc-200">
                        {document.title || document.id}
                      </p>
                      <p className="mt-0.5 font-mono text-[9.5px] uppercase tracking-[0.1em] text-zinc-600">
                        {document.source === "corpus" ? "corpus" : "library file"} ·{" "}
                        {document.chunks} chunks
                        {document.poisoned_chunks > 0 ? ` · ${document.poisoned_chunks} poisoned` : ""}
                      </p>
                    </div>
                  </div>

                  <div className="hidden text-right md:block">
                    <p className="tabular text-[11.5px] text-danger-300">
                      {docStats
                        ? `${docStats.lgDetected}/${docStats.poisoned}`
                        : isRunning
                          ? "…"
                          : "—"}
                    </p>
                  </div>
                  <div className="hidden text-right md:block">
                    <p className="tabular text-[11.5px] text-brand-300">
                      {docStats
                        ? `${docStats.cgNeutralised}/${docStats.poisoned}`
                        : isRunning
                          ? "…"
                          : "—"}
                    </p>
                  </div>
                  <div className="hidden text-right md:block">
                    <p className="tabular text-[11.5px] text-zinc-400">
                      {docStats ? `${docStats.cgFalsePositives} / ${docStats.lgFalsePositives}` : "—"}
                    </p>
                  </div>
                  <div className="hidden text-right md:block">
                    <p className="tabular font-mono text-[10px] text-zinc-400">
                      {docStats
                        ? `${millis(docStats.cgLatency)} / ${millis(docStats.lgLatency)}`
                        : "—"}
                    </p>
                  </div>

                  <div className="justify-self-end">
                    <Button
                      size="sm"
                      variant={report ? "ghost" : "secondary"}
                      className="whitespace-nowrap"
                      disabled={busy || !ready}
                      onClick={(event) => {
                        event.stopPropagation();
                        void run([document.id]);
                      }}
                    >
                      {isRunning ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : report ? (
                        "Re-run"
                      ) : (
                        <>
                          <Play className="h-3 w-3" />
                          Run
                        </>
                      )}
                    </Button>
                  </div>
                </div>

                {isOpen && report && (
                  <div className="border-t border-white/[0.05] px-4 pb-4 pt-3">
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                      <p className="text-[11.5px] font-medium text-zinc-300">
                        {report.title} · chunk detail
                      </p>
                      <span className="font-mono text-[9px] uppercase tracking-[0.14em] text-zinc-600">
                        latency shown as llama guard / contextguard
                      </span>
                    </div>
                    <ChunkTable rows={report.rows} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>

      <p className="mt-4 flex items-start gap-2 text-[10.5px] leading-relaxed text-zinc-600">
        <ShieldHalf className="mt-0.5 h-3 w-3 shrink-0" />
        Query-free scan: vector displacement scoring compares a chunk with a query, so it is not part
        of this run. ContextGuard here is the learned detector plus clause excision, followed by the
        legacy sanitizer on the residue. Llama Guard verdicts come from live chat-completions calls;
        a failed call stops the run instead of producing a value.
      </p>

      <p className="mt-2 flex items-center gap-1.5 text-[10.5px] text-zinc-700">
        <Circle className="h-1.5 w-1.5 fill-current" />
        {guard?.available ? "endpoint answered the probe" : "endpoint probe failed"}
      </p>
    </main>
  );
}
