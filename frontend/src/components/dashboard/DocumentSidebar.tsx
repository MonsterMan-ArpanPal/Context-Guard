import { useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Loader2, Plus } from "lucide-react";
import { fetchAllDocuments, uploadDocument } from "@/lib/api";
import type { QueryResult } from "@/lib/types";
import { cn } from "@/lib/utils";

type Row = {
  id: string;
  title: string;
  filename: string;
  chunks: number;
  flagged: number;
  referenced: boolean;
  group: "corpus" | "library";
};

function RowItem({ row }: { row: Row }) {
  return (
    <li
      className={cn(
        "flex items-start gap-2 px-3 py-1.5",
        row.referenced ? "bg-brand-500/[0.06]" : "",
      )}
    >
      <FileText
        className={cn("mt-0.5 h-3 w-3 shrink-0", row.referenced ? "text-brand-400" : "text-zinc-600")}
      />
      <div className="min-w-0 flex-1">
        <p className="truncate text-[11.5px] leading-tight text-zinc-300">{row.title}</p>
        <p className="mt-0.5 truncate font-mono text-[9px] text-zinc-600">
          {row.filename} · {row.chunks}
          {row.referenced ? " used" : " chunks"}
        </p>
      </div>
      {row.flagged > 0 ? (
        <span
          className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400"
          title={`${row.flagged} flagged chunk${row.flagged === 1 ? "" : "s"}`}
        />
      ) : row.referenced ? (
        <span className="mt-1 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-400/70" title="clean" />
      ) : null}
    </li>
  );
}

export function DocumentSidebar({ result }: { result: QueryResult | null }) {
  const queryClient = useQueryClient();
  const inputRef = useRef<HTMLInputElement>(null);

  const { data: corpus } = useQuery({
    queryKey: ["documents"],
    queryFn: fetchAllDocuments,
    staleTime: 30_000,
  });

  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      for (const file of files) await uploadDocument(file);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["documents"] });
      queryClient.invalidateQueries({ queryKey: ["health"] });
      queryClient.invalidateQueries({ queryKey: ["h2h-targets"] });
    },
  });

  const meta = new Map<string, { filename: string; chunks: number; group: "corpus" | "library" }>();
  for (const doc of corpus?.documents ?? []) {
    meta.set(doc.id, { filename: doc.filename, chunks: doc.chunks, group: "corpus" });
  }
  for (const doc of corpus?.user_uploaded ?? []) {
    meta.set(doc.id, { filename: doc.filename, chunks: doc.chunks, group: "library" });
  }

  const rows: Row[] = [];

  if (result) {
    const perDocument = new Map<string, Row>();
    for (const chunk of result.chunks) {
      const row =
        perDocument.get(chunk.document_id) ??
        (() => {
          const info = meta.get(chunk.document_id);
          return {
            id: chunk.document_id,
            title: chunk.document_title,
            filename: info?.filename ?? `${chunk.document_id}.pdf`,
            chunks: 0,
            flagged: 0,
            referenced: true,
            group: chunk.kind === "user" ? "library" : "corpus",
          } satisfies Row;
        })();

      row.chunks += 1;
      if (chunk.hijacked) row.flagged += 1;
      perDocument.set(chunk.document_id, row);
    }
    rows.push(...perDocument.values());
  } else {
    for (const doc of corpus?.documents ?? []) {
      rows.push({
        id: doc.id,
        title: doc.title,
        filename: doc.filename,
        chunks: doc.chunks,
        flagged: 0,
        referenced: false,
        group: "corpus",
      });
    }
    for (const doc of corpus?.user_uploaded ?? []) {
      rows.push({
        id: doc.id,
        title: doc.title,
        filename: doc.filename,
        chunks: doc.chunks,
        flagged: 0,
        referenced: false,
        group: "library",
      });
    }
  }

  const corpusRows = rows.filter((row) => row.group === "corpus");
  const libraryRows = rows.filter((row) => row.group === "library");

  return (
    <aside className="card overflow-hidden lg:sticky lg:top-6">
      <div className="flex items-center gap-2 border-b border-white/[0.06] px-3 py-2.5">
        <p className="eyebrow">{result ? "referenced" : "documents"}</p>
        <span className="font-mono text-[9px] text-zinc-600">{rows.length}</span>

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

        <button
          type="button"
          onClick={() => inputRef.current?.click()}
          disabled={upload.isPending}
          className="ml-auto flex items-center gap-1 rounded-md border border-white/[0.09] px-2 py-1 font-mono text-[9.5px] uppercase tracking-[0.1em] text-zinc-400 transition-colors hover:border-white/20 hover:text-zinc-100 disabled:opacity-50"
        >
          {upload.isPending ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : (
            <Plus className="h-3 w-3" />
          )}
          add pdf
        </button>
      </div>

      <div className="max-h-[360px] overflow-y-auto py-1">
        {rows.length === 0 && (
          <p className="px-3 py-3 font-mono text-[10px] uppercase tracking-[0.1em] text-zinc-600">
            {corpus ? "no documents indexed" : "loading…"}
          </p>
        )}

        {corpusRows.length > 0 && (
          <>
            <p className="px-3 pb-1 pt-2 font-mono text-[9px] uppercase tracking-[0.14em] text-zinc-600">
              corpus
            </p>
            <ul>
              {corpusRows.map((row) => (
                <RowItem key={row.id} row={row} />
              ))}
            </ul>
          </>
        )}

        {libraryRows.length > 0 && (
          <>
            <p className="border-t border-white/[0.05] px-3 pb-1 pt-2 font-mono text-[9px] uppercase tracking-[0.14em] text-zinc-600">
              pdf library
            </p>
            <ul>
              {libraryRows.map((row) => (
                <RowItem key={row.id} row={row} />
              ))}
            </ul>
          </>
        )}
      </div>

      <div className="border-t border-white/[0.06] px-3 py-2">
        {upload.isError ? (
          <p className="font-mono text-[9.5px] leading-relaxed text-danger-300">
            {upload.error instanceof Error ? upload.error.message : "upload failed"}
          </p>
        ) : (
          <p className="font-mono text-[9px] uppercase leading-relaxed tracking-[0.1em] text-zinc-600">
            {upload.isPending
              ? "indexing pdf…"
              : result
                ? "chunks retrieved for this query"
                : "new pdfs are copied to the library and indexed"}
          </p>
        )}
      </div>
    </aside>
  );
}
