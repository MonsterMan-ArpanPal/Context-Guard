import { BarChart3, FolderOpen, ShieldCheck } from "lucide-react";
import { Header } from "@/components/dashboard/Header";
import { GuardView } from "@/views/GuardView";
import { HeadToHeadView } from "@/views/HeadToHeadView";
import { LibraryView } from "@/views/LibraryView";
import { cn } from "@/lib/utils";
import { useStore, type View } from "@/store/useStore";

const TABS: { id: View; label: string; hint: string; icon: typeof ShieldCheck }[] = [
  { id: "guard", label: "Guard", hint: "one live query", icon: ShieldCheck },
  { id: "headtohead", label: "Head-to-head", hint: "both layers, every chunk", icon: BarChart3 },
  { id: "documents", label: "Documents", hint: "all indexed PDFs", icon: FolderOpen },
];

export default function App() {
  const { view, setView } = useStore();
  const active = TABS.some((tab) => tab.id === view) ? view : "guard";

  return (
    <div className="flex min-h-screen flex-col">
      <Header />

      <div className="sticky top-0 z-30 border-b border-white/[0.06] bg-ink-950/85 backdrop-blur-xl">
        <div className="mx-auto flex w-full max-w-[1240px] items-center gap-1 overflow-x-auto px-5 py-2 lg:px-6">
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const isActive = active === tab.id;
            return (
              <button
                key={tab.id}
                onClick={() => setView(tab.id)}
                className={cn(
                  "group relative flex shrink-0 items-center gap-2 rounded-lg px-3 py-2 text-[12.5px] font-medium transition-colors",
                  isActive
                    ? "bg-white/[0.07] text-zinc-100"
                    : "text-zinc-500 hover:bg-white/[0.03] hover:text-zinc-300",
                )}
              >
                <Icon
                  className={cn("h-3.5 w-3.5", isActive ? "text-brand-300" : "text-zinc-600")}
                />
                <span>{tab.label}</span>
                <span className="hidden font-mono text-[9px] uppercase tracking-[0.12em] text-zinc-600 sm:inline">
                  {tab.hint}
                </span>
                {isActive && (
                  <span className="absolute inset-x-2 -bottom-2 h-px bg-gradient-to-r from-transparent via-brand-400/70 to-transparent" />
                )}
              </button>
            );
          })}
        </div>
      </div>

      <div className="flex-1">
        {active === "headtohead" && <HeadToHeadView />}
        {active === "documents" && <LibraryView />}
        {active === "guard" && <GuardView />}
      </div>

      <footer className="border-t border-white/[0.05]">
        <div className="mx-auto flex w-full max-w-[1240px] flex-col gap-1 px-5 py-4 font-mono text-[9.5px] uppercase tracking-[0.14em] text-zinc-600 sm:flex-row sm:items-center sm:justify-between lg:px-6">
          <span>vector displacement scoring + dependency-parsing micro-sanitization</span>
          <span>only directive sentences are removed · facts stay intact</span>
        </div>
      </footer>
    </div>
  );
}
