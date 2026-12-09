import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowUpRight, Database, FileText, Loader2, Plus, Search, ShieldCheck, Upload } from "lucide-react";
import { fetchAllDocuments, fetchHealth, reindexFiles, uploadDocument } from "@/lib/api";
import { useStore } from "@/store/useStore";
import { DocumentViewer } from "@/components/library/DocumentViewer";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

type LibraryDoc = {
  id: string;
  title: string;
  filename: string;
  chunks: number;
  preview: string;
  kind: "benign" | "poisoned" | "user";
  group: "corpus" | "library";
  payloads: number;
};

function DocumentCard({ document }: { document: LibraryDoc }) {
  const setActiveDocument = useStore((s) => s.setActiveDocument);
  const poisoned = document.kind === "poisoned";
  const isCorpus = document.group === "corpus";

  return (
    <button
      onClick={() => setActiveDocument(document.id)}
      className={cn(
        "group relative flex h-full flex-col overflow-hidden rounded-xl border border-white/[0.07] bg-ink-900/80 p-4 text-left transition-colors",
        "hover:border-white/[0.16] hover:bg-ink-850/80",
      )}
    >
      <div
        className={cn(
          "pointer-events-none absolute inset-x-0 -top-24 h-32 opacity-0 blur-3xl transition-opacity duration-500 group-hover:opacity-100",
          poisoned ? "bg-danger-500/20" : "bg-brand-500/15",
        )}
      />
      <div className="relative flex items-center gap-2">
        <span
          className={cn(
            "grid h-8 w-8 shrink-0 place-items-center rounded-lg border",
            poisoned
              ? "border-danger-400/25 bg-danger-500/10 text-danger-300"
              : "border-brand-400/25 bg-brand-500/10 text-brand-300",
          )}
        >
          {poisoned ? <AlertTriangle className="h-3.5 w-3.5" /> : <ShieldCheck className="h-3.5 w-3.5" />}
        </span>
        <Badge tone={poisoned ? "danger" : "brand"}>{poisoned ? "poisoned" : "clean"}</Badge>
        <Badge tone="muted" className="ml-auto">
          {isCorpus ? "corpus" : "library"}
        </Badge>
      </div>

      <h3 className="relative mt-3 line-clamp-2 text-[13.5px] font-semibold leading-snug tracking-tight text-zinc-100">
        {document.title}
      </h3>
      <p className="relative mt-0.5 truncate font-mono text-[9.5px] text-zinc-600">
        {document.filename}
      </p>
      <p className="relative mt-2.5 line-clamp-3 rounded-lg border border-white/[0.05] bg-black/25 p-2.5 font-mono text-[10px] leading-relaxed text-zinc-500">
        {document.preview || "No extracted text preview."}
      </p>

      <div className="relative mt-auto flex items-center gap-2 pt-3">
        <Badge tone="muted">
          <Database className="h-2.5 w-2.5" />
          {document.chunks} chunks
        </Badge>
        {document.payloads > 0 && <Badge tone="danger">{document.payloads} payloads</Badge>}
        <span className="ml-auto flex items-center gap-1 font-mono text-[9px] uppercase tracking-[0.12em] text-zinc-600 transition-colors group-hover:text-zinc-300">
          open
          <ArrowUpRight className="h-3 w-3" />
        </span>
      </div>
    </button>
  );
}

export function LibraryView() {
  const queryClient = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);
  const [search, setSearch] = useState("");

  const { data: allDocuments, isLoading } = useQuery({
    queryKey: ["documents"],
    queryFn: fetchAllDocuments,
  });
  const { data: health } = useQuery({ queryKey: ["health"], queryFn: fetchHealth, retry: 0 });

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["documents"] });
    queryClient.invalidateQueries({ queryKey: ["health"] });
    queryClient.invalidateQueries({ queryKey: ["h2h-targets"] });
  };

  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      const results = [];
      for (const file of files) results.push(await uploadDocument(file));
      return results;
    },
    onSuccess: refresh,
  });

  const sync = useMutation({ mutationFn: reindexFiles, onSuccess: refresh });

  const documents = useMemo<LibraryDoc[]>(() => {
    const corpus: LibraryDoc[] = (allDocuments?.documents ?? []).map((doc) => ({
      id: doc.id,
      title: doc.title,
      filename: doc.filename,
      chunks: doc.chunks,
      preview: doc.preview,
      kind: doc.kind,
      group: "corpus",
      payloads: doc.injections.length,
    }));
    const library: LibraryDoc[] = (allDocuments?.user_uploaded ?? []).map((doc) => ({
      id: doc.id,
      title: doc.title,
      filename: doc.filename,
      chunks: doc.chunks,
      preview: doc.preview,
      kind: "user",
      group: "library",
      payloads: 0,
    }));
    return [...corpus, ...library];
  }, [allDocuments]);

  const filtered = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return documents;
    return documents.filter(
      (doc) =>
        doc.title.toLowerCase().includes(needle) || doc.filename.toLowerCase().includes(needle),
    );
  }, [documents, search]);

  const poisoned = documents.filter((doc) => doc.kind === "poisoned").length;
  const libraryFiles = documents.filter((doc) => doc.group === "library").length;

  return (
    <main className="mx-auto w-full max-w-[1240px] px-5 py-7 lg:px-6">
      <div className="flex flex-col gap-5 lg:flex-row lg:items-end lg:justify-between">
        <div className="max-w-2xl">
          <p className="eyebrow">one folder · every pdf · one index</p>
          <h1 className="mt-2 text-2xl font-semibold tracking-tight text-zinc-100">PDF library</h1>
          <p className="mt-2 text-[12.5px] leading-relaxed text-zinc-500">
            Every PDF lives in <span className="font-mono text-zinc-400">backend/data/library</span>.
            A file added from any folder is copied there and indexed once. New sentences join
            retrieval immediately, and every document shows up in the Guard and Head-to-head tabs.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={inputRef}
            type="file"
            accept="application/pdf,.pdf"
            multiple
            className="hidden"
            onChange={(event) => {
              const files = Array.from(event.target.files ?? []);
              event.target.value = "";
              if (files.length) upload.mutate(files);
            }}
          />
          <Button
            variant="secondary"
            size="md"
            disabled={sync.isPending || upload.isPending}
            onClick={() => sync.mutate()}
          >
            {sync.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Database className="h-4 w-4" />}
            Sync folder
          </Button>
          <Button
            size="md"
            disabled={upload.isPending}
            onClick={() => inputRef.current?.click()}
          >
            {upload.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
            Add PDF
          </Button>
        </div>
      </div>

      <div className="mt-5 grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[
          { label: "pdfs", value: documents.length, icon: FileText },
          { label: "curated corpus", value: documents.length - libraryFiles, icon: ShieldCheck },
          { label: "library files", value: libraryFiles, icon: Upload },
          { label: "indexed chunks", value: health?.chunks ?? 0, icon: Database },
        ].map(({ label, value, icon: Icon }) => (
          <div
            key={label}
            className="flex items-center gap-3 rounded-xl border border-white/[0.07] bg-ink-900/70 px-4 py-3"
          >
            <Icon className="h-3.5 w-3.5 shrink-0 text-zinc-600" />
            <div className="min-w-0">
              <div className="font-mono text-lg leading-none tabular text-zinc-100">{value}</div>
              <div className="mt-1 font-mono text-[9px] uppercase tracking-[0.14em] text-zinc-600">
                {label}
              </div>
            </div>
          </div>
        ))}
      </div>

      {(upload.isError || sync.isError) && (
        <p className="mt-4 rounded-xl border border-danger-400/20 bg-danger-500/[0.06] px-4 py-3 text-[11.5px] text-danger-300">
          {(upload.error ?? sync.error) instanceof Error
            ? ((upload.error ?? sync.error) as Error).message
            : "The request failed. Check that the API is running."}
        </p>
      )}

      {upload.isSuccess && (
        <p className="mt-4 rounded-xl border border-brand-400/20 bg-brand-500/[0.06] px-4 py-3 text-[11.5px] text-brand-300">
          Uploaded and indexed {upload.data.reduce((sum, result) => sum + result.indexed, 0)} file
          {upload.data.reduce((sum, result) => sum + result.indexed, 0) === 1 ? "" : "s"}.
        </p>
      )}

      <div className="mt-5 flex flex-col gap-2 sm:flex-row sm:items-center">
        <label className="flex flex-1 items-center gap-2 rounded-xl border border-white/[0.08] bg-black/25 px-3 py-2 focus-within:border-brand-400/40">
          <Search className="h-3.5 w-3.5 shrink-0 text-zinc-600" />
          <input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search by title or file name…"
            className="w-full bg-transparent text-[12.5px] text-zinc-200 placeholder:text-zinc-600 focus:outline-none"
          />
          {search && (
            <button
              onClick={() => setSearch("")}
              className="font-mono text-[9.5px] uppercase tracking-[0.12em] text-zinc-600 hover:text-zinc-300"
            >
              clear
            </button>
          )}
        </label>
        <p className="font-mono text-[9.5px] uppercase tracking-[0.14em] text-zinc-600">
          {filtered.length}/{documents.length} shown · {poisoned} poisoned
        </p>
      </div>

      <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {isLoading &&
          Array.from({ length: 6 }).map((_, index) => (
            <div
              key={index}
              className="h-[214px] animate-pulse rounded-xl border border-white/[0.05] bg-white/[0.02]"
            />
          ))}

                  {!isLoading &&
          filtered.map((document) => (
            <DocumentCard key={document.id} document={document} />
          ))}

        {!isLoading && filtered.length === 0 && (
          <div className="col-span-full rounded-xl border border-dashed border-white/[0.09] px-6 py-10 text-center">
            <p className="text-[12.5px] text-zinc-400">
              {documents.length === 0 ? "No PDF is indexed yet." : "No PDF matches that search."}
            </p>
            <p className="mt-1 text-[11.5px] text-zinc-600">
              Add a PDF here, or drop it into backend/data/library and choose Sync folder.
            </p>
          </div>
        )}
      </div>

      <DocumentViewer />
    </main>
  );
}
