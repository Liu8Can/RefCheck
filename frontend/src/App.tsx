import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  Copy,
  Download,
  ExternalLink,
  FileUp,
  Loader2,
  Moon,
  Play,
  ShieldCheck,
  Square,
  Sun,
  X,
  XCircle,
} from "lucide-react";
import { Badge, Button, Card } from "@/components/ui";
import { cn } from "@/lib-utils";
import type {
  CheckResult,
  DatabaseId,
  ExportFormat,
  ParsedReference,
  ProgressEvent,
  Status,
} from "@/types/api";

const DATABASES: { id: DatabaseId; label: string; secondRound?: boolean }[] = [
  { id: "crossref", label: "Crossref" },
  { id: "openalex", label: "OpenAlex" },
  { id: "europepmc", label: "Europe PMC" },
  { id: "semanticscholar", label: "Semantic Scholar", secondRound: true },
  { id: "pubmed", label: "PubMed", secondRound: true },
];

const STATUS_META: Record<
  Status,
  { label: string; variant: "emerald" | "amber" | "rose" | "slate" }
> = {
  verified: { label: "已验证", variant: "emerald" },
  partial: { label: "部分匹配", variant: "amber" },
  not_found: { label: "未找到", variant: "rose" },
  error: { label: "解析失败", variant: "slate" },
};

interface Toast {
  id: number;
  text: string;
}

function api() {
  return window.pywebview?.api;
}

export default function App() {
  const [dark, setDark] = useState(false);
  const [input, setInput] = useState("");
  const [inputOpen, setInputOpen] = useState(true);
  const [refs, setRefs] = useState<ParsedReference[]>([]);
  const [results, setResults] = useState<CheckResult[]>([]);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<ProgressEvent | null>(null);
  const [enabled, setEnabled] = useState<Set<DatabaseId>>(
    new Set(DATABASES.map((d) => d.id)),
  );
  const [concurrency, setConcurrency] = useState(8);
  const [selected, setSelected] = useState<CheckResult | null>(null);
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [dragging, setDragging] = useState(false);
  const toastId = useRef(0);
  const brokenSeen = useRef<Set<string>>(new Set());

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  const pushToast = useCallback((text: string) => {
    const id = ++toastId.current;
    setToasts((t) => [...t, { id, text }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 6000);
  }, []);

  // 粘贴后自动识别条目数
  useEffect(() => {
    const timer = setTimeout(async () => {
      if (!input.trim()) {
        setRefs([]);
        return;
      }
      const parsed = await api()?.parse_preview(input);
      if (parsed) setRefs(parsed);
    }, 300);
    return () => clearTimeout(timer);
  }, [input]);

  useEffect(() => {
    window.__refcheck_progress = (event) => {
      setProgress(event);
      for (const source of event.circuit_broken) {
        if (!brokenSeen.current.has(source)) {
          brokenSeen.current.add(source);
          pushToast(`${source} 连续失败，已自动熔断跳过该数据源`);
        }
      }
    };
    return () => {
      window.__refcheck_progress = undefined;
    };
  }, [pushToast]);

  const counts = useMemo(() => {
    const c = { verified: 0, partial: 0, not_found: 0, error: 0 };
    for (const r of results) c[r.status] += 1;
    return c;
  }, [results]);

  async function handleVerify() {
    const a = api();
    if (!a || refs.length === 0) return;
    setRunning(true);
    setResults([]);
    setProgress({ done: 0, total: refs.length, eta_seconds: null, circuit_broken: [] });
    brokenSeen.current.clear();
    try {
      const out = await a.verify(refs, {
        databases: DATABASES.filter((d) => !d.secondRound && enabled.has(d.id)).map(
          (d) => d.id,
        ),
        second_round_databases: DATABASES.filter(
          (d) => d.secondRound && enabled.has(d.id),
        ).map((d) => d.id),
        concurrency,
        timeout_seconds: 15,
        circuit_breaker_threshold: 3,
      });
      setResults(out);
      setInputOpen(false);
    } finally {
      setRunning(false);
      setProgress(null);
    }
  }

  async function handleImport() {
    const parsed = await api()?.import_file();
    if (parsed && parsed.length > 0) {
      setRefs(parsed);
      setInput(parsed.map((r) => r.raw).join("\n"));
      pushToast(`已导入 ${parsed.length} 条参考文献`);
    }
  }

  async function handleDrop(e: React.DragEvent) {
    e.preventDefault();
    setDragging(false);
    const file = e.dataTransfer.files[0];
    if (!file) return;
    if (file.name.toLowerCase().endsWith(".docx")) {
      pushToast("docx 请用「导入文件」按钮选择（需本地解析）");
      return;
    }
    const text = await file.text();
    setInput(text);
    pushToast(`已读取 ${file.name}`);
  }

  async function handleExport(format: ExportFormat) {
    const path = await api()?.export_results(results, format);
    if (path) pushToast(`已导出到 ${path}`);
  }

  const percent =
    progress && progress.total > 0
      ? Math.round((progress.done / progress.total) * 100)
      : 0;

  return (
    <div className="min-h-full bg-[#F8FAFC] text-slate-900 dark:bg-slate-950 dark:text-slate-100">
      <header className="mx-auto flex max-w-6xl items-center justify-between px-6 pt-8 pb-4">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-600 text-white shadow-sm">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-lg font-semibold tracking-tight">
              引真 RefCheck
            </h1>
            <p className="text-xs text-slate-500 dark:text-slate-400">
              本地参考文献核查 · 无账号 · 无遥测
            </p>
          </div>
        </div>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => setDark((d) => !d)}
          aria-label="切换深色模式"
        >
          {dark ? <Sun /> : <Moon />}
        </Button>
      </header>

      <main className="mx-auto max-w-6xl space-y-4 px-6 pb-16">
        {/* 输入区 */}
        <Card className="p-5">
          <button
            className="flex w-full items-center justify-between text-left"
            onClick={() => setInputOpen((o) => !o)}
          >
            <span className="flex items-center gap-2 text-sm font-medium">
              参考文献输入
              {refs.length > 0 && (
                <Badge variant="emerald">
                  <span className="tabular-nums">{refs.length}</span> 条已识别
                </Badge>
              )}
            </span>
            <ChevronDown
              className={cn(
                "h-4 w-4 text-slate-400 transition-transform",
                inputOpen && "rotate-180",
              )}
            />
          </button>

          {inputOpen && (
            <div className="mt-4 space-y-4">
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setDragging(true);
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={handleDrop}
                className={cn(
                  "rounded-xl border border-dashed transition-colors",
                  dragging
                    ? "border-emerald-500 bg-emerald-50/60 dark:bg-emerald-500/10"
                    : "border-slate-300 dark:border-slate-700",
                )}
              >
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder={
                    "粘贴参考文献（GB/T 7714 / APA / BibTeX / RIS 均可，条数不限），或把 .txt / .md / .bib / .ris 文件拖到这里…"
                  }
                  rows={8}
                  className="w-full resize-y rounded-xl bg-transparent p-4 text-sm leading-relaxed outline-none placeholder:text-slate-400"
                />
              </div>

              <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  {DATABASES.map((d) => (
                    <button
                      key={d.id}
                      onClick={() =>
                        setEnabled((prev) => {
                          const next = new Set(prev);
                          if (next.has(d.id)) next.delete(d.id);
                          else next.add(d.id);
                          return next;
                        })
                      }
                      className={cn(
                        "rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset transition-colors",
                        enabled.has(d.id)
                          ? "bg-slate-900 text-white ring-slate-900 dark:bg-slate-100 dark:text-slate-900 dark:ring-slate-100"
                          : "bg-transparent text-slate-400 ring-slate-300 hover:text-slate-600 dark:ring-slate-700",
                      )}
                      title={d.secondRound ? "第二轮补查数据源" : "第一轮数据源"}
                    >
                      {d.label}
                      {d.secondRound && <span className="opacity-60"> · 补查</span>}
                    </button>
                  ))}
                </div>
                <label className="flex items-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                  并发
                  <input
                    type="number"
                    min={1}
                    max={32}
                    value={concurrency}
                    onChange={(e) =>
                      setConcurrency(
                        Math.max(1, Math.min(32, Number(e.target.value) || 8)),
                      )
                    }
                    className="h-8 w-16 rounded-lg border border-slate-200 bg-white px-2 text-center text-sm tabular-nums outline-none focus:border-emerald-500 dark:border-slate-800 dark:bg-slate-900"
                  />
                </label>
                <div className="ml-auto flex gap-2">
                  <Button variant="secondary" onClick={handleImport} disabled={running}>
                    <FileUp /> 导入文件
                  </Button>
                  {running ? (
                    <Button variant="destructive" onClick={() => api()?.stop()}>
                      <Square /> 停止
                    </Button>
                  ) : (
                    <Button onClick={handleVerify} disabled={refs.length === 0}>
                      <Play /> 开始核查
                    </Button>
                  )}
                </div>
              </div>
            </div>
          )}

          {running && progress && (
            <div className="mt-4 space-y-2">
              <div className="h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800">
                <div
                  className="progress-shimmer h-full rounded-full transition-all duration-300"
                  style={{ width: `${percent}%` }}
                />
              </div>
              <p className="text-xs text-slate-500 tabular-nums dark:text-slate-400">
                {progress.done} / {progress.total}（{percent}%）
                {progress.eta_seconds != null &&
                  ` · 预计剩余 ${Math.ceil(progress.eta_seconds)} 秒`}
              </p>
            </div>
          )}
        </Card>

        {/* 结果区 */}
        {results.length > 0 && (
          <Card className="overflow-hidden">
            <div className="flex flex-wrap items-center gap-3 border-b border-slate-100 px-5 py-4 dark:border-slate-800">
              <span className="text-sm font-medium">
                核查结果
                <span className="ml-2 text-slate-500 tabular-nums dark:text-slate-400">
                  共 {results.length} 条
                </span>
              </span>
              <Badge variant="emerald">
                已验证 <span className="tabular-nums">{counts.verified}</span>
              </Badge>
              <Badge variant="amber">
                部分匹配 <span className="tabular-nums">{counts.partial}</span>
              </Badge>
              <Badge variant="rose">
                未找到 <span className="tabular-nums">{counts.not_found}</span>
              </Badge>
              <div className="ml-auto flex gap-2">
                <Button variant="secondary" size="sm" onClick={() => handleExport("csv")}>
                  <Download /> CSV
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => handleExport("gbt7714")}
                >
                  <Download /> 修正版
                </Button>
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => handleExport("bibtex")}
                >
                  <Download /> BibTeX
                </Button>
                <Button variant="secondary" size="sm" onClick={() => handleExport("json")}>
                  <Download /> JSON
                </Button>
              </div>
            </div>

            <ul className="divide-y divide-slate-100 dark:divide-slate-800/70">
              {results.map((r) => (
                <li key={r.index}>
                  <button
                    onClick={() => setSelected(r)}
                    className="flex w-full items-center gap-4 px-5 py-3.5 text-left transition-colors hover:bg-slate-50 dark:hover:bg-slate-800/50"
                  >
                    <span className="w-8 shrink-0 text-right text-xs text-slate-400 tabular-nums">
                      {r.index + 1}
                    </span>
                    <StatusIcon status={r.status} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm font-medium">
                        {r.found_title || r.parsed.title || r.raw}
                      </span>
                      <span className="mt-0.5 block truncate text-xs text-slate-500 dark:text-slate-400">
                        {[
                          r.found_authors.slice(0, 3).join(", "),
                          r.found_journal,
                          r.found_year,
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                        {r.duplicate_of != null &&
                          ` · 与第 ${r.duplicate_of + 1} 条重复`}
                        {r.retracted && " · 已撤稿"}
                      </span>
                    </span>
                    <span className="hidden shrink-0 gap-3 text-xs text-slate-500 tabular-nums md:flex dark:text-slate-400">
                      <span>题名 {r.scores.title.toFixed(2)}</span>
                      <span>作者 {r.scores.author.toFixed(2)}</span>
                      <span>刊名 {r.scores.venue.toFixed(2)}</span>
                    </span>
                    <Badge variant={STATUS_META[r.status].variant}>
                      {STATUS_META[r.status].label}
                    </Badge>
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        )}

        {results.length === 0 && !running && (
          <p className="pt-6 text-center text-sm text-slate-400 dark:text-slate-500">
            粘贴参考文献后点「开始核查」，逐字段打分、给 DOI 和修正版。
            判定为未找到的条目不会生成修正版，避免把疑似条目当正确答案。
          </p>
        )}
      </main>

      {selected && (
        <DetailDrawer
          result={selected}
          onClose={() => setSelected(null)}
          onCopy={async (text) => {
            await api()?.copy_to_clipboard(text);
            pushToast("已复制 DOI");
          }}
        />
      )}

      {/* Toast */}
      <div className="pointer-events-none fixed right-6 bottom-6 z-50 space-y-2">
        {toasts.map((t) => (
          <div
            key={t.id}
            className="toast-in flex items-center gap-2 rounded-xl bg-slate-900 px-4 py-3 text-sm text-white shadow-lg dark:bg-slate-100 dark:text-slate-900"
          >
            <AlertTriangle className="h-4 w-4 text-amber-400" />
            {t.text}
          </div>
        ))}
      </div>
    </div>
  );
}

function StatusIcon({ status }: { status: Status }) {
  if (status === "verified")
    return <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-500" />;
  if (status === "partial")
    return <AlertTriangle className="h-5 w-5 shrink-0 text-amber-500" />;
  if (status === "not_found")
    return <XCircle className="h-5 w-5 shrink-0 text-rose-500" />;
  return <XCircle className="h-5 w-5 shrink-0 text-slate-400" />;
}

/** 详情抽屉：原始输入 vs 数据库匹配结果的逐字段 Diff 对比。 */
function DetailDrawer({
  result: r,
  onClose,
  onCopy,
}: {
  result: CheckResult;
  onClose: () => void;
  onCopy: (text: string) => void;
}) {
  const rows: {
    label: string;
    input: string;
    found: string;
    score: number;
  }[] = [
    {
      label: "题名",
      input: r.parsed.title,
      found: r.found_title,
      score: r.scores.title,
    },
    {
      label: "作者",
      input: r.parsed.authors.join(", "),
      found: r.found_authors.join(", "),
      score: r.scores.author,
    },
    {
      label: "刊名",
      input: r.parsed.journal,
      found: r.found_journal,
      score: r.scores.venue,
    },
    {
      label: "年份",
      input: r.parsed.year ? String(r.parsed.year) : "",
      found: r.found_year ? String(r.found_year) : "",
      score: r.scores.year,
    },
  ];

  return (
    <div className="fixed inset-0 z-40">
      <div className="absolute inset-0 bg-slate-950/30 backdrop-blur-[2px]" onClick={onClose} />
      <aside className="drawer-slide absolute top-0 right-0 flex h-full w-full max-w-xl flex-col bg-white shadow-2xl dark:bg-slate-900">
        <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4 dark:border-slate-800">
          <div className="flex items-center gap-3">
            <span className="text-sm font-semibold">第 {r.index + 1} 条详情</span>
            <Badge variant={STATUS_META[r.status].variant}>
              {STATUS_META[r.status].label}
            </Badge>
            <span className="text-xs text-slate-500 tabular-nums dark:text-slate-400">
              置信度 {r.confidence.toFixed(3)}
              {r.source && ` · ${r.source}`}
              {r.from_cache && " · 缓存"}
            </span>
          </div>
          <Button variant="ghost" size="icon" onClick={onClose} aria-label="关闭">
            <X />
          </Button>
        </div>

        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
          <section>
            <h3 className="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">
              原始输入
            </h3>
            <p className="rounded-xl bg-slate-50 p-4 text-sm leading-relaxed break-words dark:bg-slate-800/60">
              {r.raw}
            </p>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium tracking-wide text-slate-400 uppercase">
              逐字段对比
            </h3>
            {rows.map((row) => (
              <div
                key={row.label}
                className="rounded-xl border border-slate-100 p-4 dark:border-slate-800"
              >
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-medium text-slate-500 dark:text-slate-400">
                    {row.label}
                  </span>
                  <span
                    className={cn(
                      "text-xs font-medium tabular-nums",
                      row.score >= 0.93
                        ? "text-emerald-600 dark:text-emerald-400"
                        : row.score >= 0.8
                          ? "text-amber-600 dark:text-amber-400"
                          : "text-rose-600 dark:text-rose-400",
                    )}
                  >
                    {row.score.toFixed(2)}
                  </span>
                </div>
                <p className="text-sm break-words text-slate-500 line-through decoration-rose-300 decoration-1 dark:text-slate-400 dark:decoration-rose-500/60">
                  {row.input || "（未解析出）"}
                </p>
                <p className="mt-1 text-sm font-medium break-words">
                  {row.found || "（数据库无此字段）"}
                </p>
              </div>
            ))}
          </section>

          {r.author_pairs.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">
                作者逐个配对
              </h3>
              <ul className="space-y-1.5 text-sm">
                {r.author_pairs.map((p, i) => (
                  <li key={i} className="flex items-center gap-2">
                    {p.matched_author || p.note ? (
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
                    ) : (
                      <XCircle className="h-4 w-4 shrink-0 text-rose-500" />
                    )}
                    <span>
                      {p.input_author}
                      <span className="text-slate-400"> → </span>
                      {p.matched_author || p.note || "未匹配"}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {r.mismatches.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">
                差异说明
              </h3>
              <ul className="space-y-1.5 text-sm text-amber-700 dark:text-amber-400">
                {r.mismatches.map((m, i) => (
                  <li key={i} className="flex gap-2">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                    {m}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {r.doi && (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">
                DOI
              </h3>
              <div className="flex items-center gap-2">
                <code className="rounded-lg bg-slate-50 px-3 py-2 font-mono text-sm break-all dark:bg-slate-800/60">
                  {r.doi}
                </code>
                <Button variant="secondary" size="sm" onClick={() => onCopy(r.doi)}>
                  <Copy /> 复制
                </Button>
                <a
                  href={`https://doi.org/${r.doi}`}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex h-8 items-center gap-1 rounded-lg px-2 text-xs font-medium text-emerald-700 hover:bg-emerald-50 dark:text-emerald-400 dark:hover:bg-emerald-500/10"
                >
                  <ExternalLink className="h-3.5 w-3.5" /> 打开
                </a>
              </div>
            </section>
          )}

          {r.corrected_reference ? (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-slate-400 uppercase">
                GB/T 7714 修正版
              </h3>
              <p className="rounded-xl bg-emerald-50/70 p-4 text-sm leading-relaxed break-words dark:bg-emerald-500/10">
                {r.corrected_reference}
              </p>
            </section>
          ) : (
            r.status === "not_found" && (
              <p className="flex gap-2 rounded-xl bg-rose-50 p-4 text-sm text-rose-700 dark:bg-rose-500/10 dark:text-rose-400">
                <Loader2 className="hidden" />
                未找到可靠匹配，不生成修正版——请人工核对这条文献是否真实存在，
                中文期刊可再查知网/万方。
              </p>
            )
          )}
        </div>
      </aside>
    </div>
  );
}
