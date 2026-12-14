"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle, CheckCircle2, ChevronDown, Copy, Download, ExternalLink,
  FileUp, Moon, Play, ShieldCheck, Square, Sun, Terminal, X, XCircle,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import type {
  CheckResult, DatabaseId, ExportFormat, ParsedReference, ProgressEvent, Status,
} from "@/lib/engine/types";

const DATABASES: { id: DatabaseId; label: string; secondRound?: boolean }[] = [
  { id: "crossref", label: "Crossref" },
  { id: "openalex", label: "OpenAlex" },
  { id: "europepmc", label: "Europe PMC" },
  { id: "semanticscholar", label: "Semantic Scholar", secondRound: true },
  { id: "pubmed", label: "PubMed", secondRound: true },
];

const STATUS_META: Record<Status, { label: string; variant: "emerald" | "amber" | "rose" | "violet" }> = {
  verified: { label: "已验证", variant: "emerald" },
  partial: { label: "部分匹配", variant: "amber" },
  not_found: { label: "未找到", variant: "rose" },
  error: { label: "异常/重试", variant: "violet" },
};

function StatusIcon({ status }: { status: Status }) {
  if (status === "verified") return <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-500" />;
  if (status === "partial") return <AlertTriangle className="h-5 w-5 shrink-0 text-amber-500" />;
  if (status === "error") return <AlertTriangle className="h-5 w-5 shrink-0 text-violet-500" />;
  return <XCircle className="h-5 w-5 shrink-0 text-rose-500" />;
}

export default function Home() {
  const [dark, setDark] = useState(false);
  const [input, setInput] = useState("");
  const [inputOpen, setInputOpen] = useState(true);
  const [refs, setRefs] = useState<ParsedReference[]>([]);
  const [results, setResults] = useState<CheckResult[]>([]);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<ProgressEvent | null>(null);
  const [enabled, setEnabled] = useState<Set<DatabaseId>>(new Set(DATABASES.map((d) => d.id)));
  const [concurrency, setConcurrency] = useState(8);
  const [selected, setSelected] = useState<CheckResult | null>(null);
  const [logs, setLogs] = useState<string[]>([]);
  const [consoleOpen, setConsoleOpen] = useState(false);
  const [filter, setFilter] = useState<"all" | Status | "bad">("all");
  const [toast, setToast] = useState("");
  const [dragging, setDragging] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const logBoxRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => { document.documentElement.classList.toggle("dark", dark); }, [dark]);
  useEffect(() => {
    const box = logBoxRef.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [logs, consoleOpen]);

  const showToast = useCallback((text: string) => {
    setToast(text);
    setTimeout(() => setToast(""), 4000);
  }, []);

  useEffect(() => {
    const timer = setTimeout(async () => {
      if (!input.trim()) { setRefs([]); return; }
      const res = await fetch("/api/parse", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: input }),
      });
      const data = await res.json();
      setRefs(data.refs ?? []);
    }, 300);
    return () => clearTimeout(timer);
  }, [input]);

  const counts = useMemo(() => {
    const c = { verified: 0, partial: 0, not_found: 0, error: 0 };
    for (const r of results) c[r.status] += 1;
    return c;
  }, [results]);

  const visibleResults = useMemo(() => {
    if (filter === "all") return results;
    if (filter === "bad") return results.filter((r) => r.status === "not_found" || r.status === "error");
    return results.filter((r) => r.status === filter);
  }, [results, filter]);

  async function handleVerify() {
    if (refs.length === 0) return;
    setRunning(true); setResults([]); setLogs([]); setFilter("all"); setConsoleOpen(true);
    setProgress({ done: 0, total: refs.length, eta_seconds: null, circuit_broken: [], log: "" });
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      const res = await fetch("/api/verify", {
        method: "POST", headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          refs,
          options: {
            databases: DATABASES.filter((d) => !d.secondRound && enabled.has(d.id)).map((d) => d.id),
            second_round_databases: DATABASES.filter((d) => d.secondRound && enabled.has(d.id)).map((d) => d.id),
            concurrency, timeout_seconds: 15, circuit_breaker_threshold: 5,
          },
        }),
      });
      const reader = res.body!.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() ?? "";
        for (const chunk of chunks) {
          const event = chunk.match(/^event: (.+)$/m)?.[1];
          const dataLine = chunk.match(/^data: (.+)$/m)?.[1];
          if (!event || !dataLine) continue;
          const data = JSON.parse(dataLine);
          if (event === "log") setLogs((prev) => [...prev.slice(-2000), data.line]);
          else if (event === "progress") setProgress(data);
          else if (event === "result") { setResults(data.results); setInputOpen(false); }
          else if (event === "error") showToast(`核查出错：${data.message}`);
        }
      }
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) {
        showToast("核查请求失败，见诊断日志");
      }
    } finally {
      setRunning(false); setProgress(null); abortRef.current = null;
    }
  }

  async function handleExport(format: ExportFormat) {
    const res = await fetch("/api/export", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ results, format }),
    });
    const blob = await res.blob();
    const names: Record<ExportFormat, string> = {
      csv: "核查结果.csv", gbt7714: "修正版参考文献.txt",
      bibtex: "参考文献.bib", json: "核查结果.json",
    };
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = names[format];
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function readFile(file: File) {
    if (file.name.toLowerCase().endsWith(".docx")) {
      showToast("docx 请先另存为 txt 再导入");
      return;
    }
    setInput(await file.text());
    showToast(`已读取 ${file.name}`);
  }

  const percent = progress && progress.total > 0
    ? Math.round((progress.done / progress.total) * 100) : 0;

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-30 border-b border-border/60 bg-background/80 backdrop-blur-xl">
        <div className="mx-auto flex max-w-6xl items-center justify-between px-6 py-3">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-[10px] bg-emerald-600 text-white shadow-sm">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-[15px] leading-tight font-semibold tracking-tight">引真 RefCheck</h1>
              <p className="text-xs text-muted-foreground">本地参考文献核查 · 无账号 · 无遥测</p>
            </div>
          </div>
          <Button variant="ghost" size="icon" onClick={() => setDark((d) => !d)} aria-label="切换深色模式">
            {dark ? <Sun /> : <Moon />}
          </Button>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-4 px-6 pt-6 pb-16">
        <Card className="p-5">
          <button className="flex w-full items-center justify-between text-left"
            onClick={() => setInputOpen((o) => !o)}>
            <span className="flex items-center gap-2 text-sm font-medium">
              参考文献输入
              {refs.length > 0 && (
                <Badge variant="emerald"><span className="tabular-nums">{refs.length}</span> 条已识别</Badge>
              )}
            </span>
            <ChevronDown className={cn("h-4 w-4 text-muted-foreground transition-transform", inputOpen && "rotate-180")} />
          </button>

          {inputOpen && (
            <div className="mt-4 space-y-4">
              <div
                onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => { e.preventDefault(); setDragging(false); const f = e.dataTransfer.files[0]; if (f) readFile(f); }}
                className={cn("rounded-xl border border-dashed transition-colors",
                  dragging ? "border-emerald-500 bg-emerald-50/60 dark:bg-emerald-500/10" : "border-border")}
              >
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  placeholder="粘贴参考文献（GB/T 7714 / APA / BibTeX / RIS 均可，条数不限），或把 .txt / .md / .bib / .ris 文件拖到这里…"
                  rows={8}
                  className="w-full resize-y rounded-xl bg-transparent p-4 text-sm leading-relaxed outline-none placeholder:text-muted-foreground/70"
                />
              </div>

              <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  {DATABASES.map((d) => (
                    <button key={d.id}
                      onClick={() => setEnabled((prev) => {
                        const next = new Set(prev);
                        if (next.has(d.id)) next.delete(d.id); else next.add(d.id);
                        return next;
                      })}
                      className={cn(
                        "rounded-full px-2.5 py-1 text-xs font-medium ring-1 ring-inset transition-colors",
                        enabled.has(d.id)
                          ? "bg-primary text-primary-foreground ring-primary"
                          : "text-muted-foreground ring-border hover:text-foreground",
                      )}
                      title={d.secondRound ? "第二轮补查数据源" : "第一轮数据源"}>
                      {d.label}
                      {d.secondRound && <span className="opacity-60"> · 补查</span>}
                    </button>
                  ))}
                </div>
                <label className="flex items-center gap-2 text-xs text-muted-foreground">
                  并发
                  <input type="number" min={1} max={32} value={concurrency}
                    onChange={(e) => setConcurrency(Math.max(1, Math.min(32, Number(e.target.value) || 8)))}
                    className="h-8 w-16 rounded-lg border border-border bg-card px-2 text-center text-sm tabular-nums outline-none focus:border-emerald-500" />
                </label>
                <div className="ml-auto flex gap-2">
                  <input ref={fileRef} type="file" accept=".txt,.md,.bib,.ris" className="hidden"
                    onChange={(e) => { const f = e.target.files?.[0]; if (f) readFile(f); }} />
                  <Button variant="secondary" onClick={() => fileRef.current?.click()} disabled={running}>
                    <FileUp /> 导入文件
                  </Button>
                  {running ? (
                    <Button variant="destructive" onClick={() => abortRef.current?.abort()}>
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
              <div className="h-2 overflow-hidden rounded-full bg-muted">
                <div className="progress-shimmer h-full rounded-full transition-all duration-300"
                  style={{ width: `${percent}%` }} />
              </div>
              <p className="text-xs text-muted-foreground tabular-nums">
                {progress.done} / {progress.total}（{percent}%）
                {progress.eta_seconds != null && ` · 预计剩余 ${Math.ceil(progress.eta_seconds)} 秒`}
                {progress.circuit_broken.length > 0 &&
                  ` · 已熔断：${progress.circuit_broken.join("、")}`}
              </p>
            </div>
          )}
        </Card>

        {results.length > 0 && (
          <>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              {([
                { key: "all", label: "总计", value: results.length, accent: "text-foreground", bar: "bg-foreground" },
                { key: "verified", label: "已验证", value: counts.verified, accent: "text-emerald-600 dark:text-emerald-400", bar: "bg-emerald-500" },
                { key: "partial", label: "部分匹配", value: counts.partial, accent: "text-amber-600 dark:text-amber-400", bar: "bg-amber-500" },
                { key: "bad", label: "未找到 / 异常", value: counts.not_found + counts.error, accent: "text-rose-600 dark:text-rose-400", bar: "bg-rose-500" },
              ] as const).map((card) => (
                <button key={card.key} onClick={() => setFilter(card.key)}
                  className={cn(
                    "fade-in rounded-xl border bg-card p-4 text-left shadow-[0_1px_3px_rgba(15,23,42,0.04)] transition-all hover:-translate-y-px hover:shadow-md",
                    filter === card.key ? "border-foreground ring-1 ring-foreground" : "border-border",
                  )}>
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-medium tracking-wide text-muted-foreground">{card.label}</span>
                    <span className={cn("h-1.5 w-6 rounded-full", card.bar)} />
                  </div>
                  <div className={cn("mt-2 text-3xl font-semibold tabular-nums", card.accent)}>{card.value}</div>
                  <div className="mt-1 text-xs text-muted-foreground tabular-nums">
                    {Math.round((card.value / results.length) * 100)}%
                    {card.key === "bad" && counts.error > 0 && ` · 其中异常 ${counts.error}`}
                  </div>
                </button>
              ))}
            </div>

            <Card className="overflow-hidden">
              <div className="flex flex-wrap items-center gap-3 border-b border-border/70 px-5 py-3.5">
                <span className="text-sm font-medium">
                  核查结果
                  <span className="ml-2 text-muted-foreground tabular-nums">
                    {filter === "all" ? `共 ${results.length} 条` : `筛选后 ${visibleResults.length} 条`}
                  </span>
                </span>
                <div className="ml-auto flex gap-2">
                  <Button variant="secondary" size="sm" onClick={() => handleExport("csv")}><Download /> CSV</Button>
                  <Button variant="secondary" size="sm" onClick={() => handleExport("gbt7714")}><Download /> 修正版</Button>
                  <Button variant="secondary" size="sm" onClick={() => handleExport("bibtex")}><Download /> BibTeX</Button>
                  <Button variant="secondary" size="sm" onClick={() => handleExport("json")}><Download /> JSON</Button>
                </div>
              </div>
              <ul className="divide-y divide-border/60">
                {visibleResults.map((r) => (
                  <li key={r.index}>
                    <button onClick={() => setSelected(r)}
                      className="flex w-full items-center gap-4 px-5 py-3.5 text-left transition-colors hover:bg-accent/60">
                      <span className="w-8 shrink-0 text-right text-xs text-muted-foreground tabular-nums">{r.index + 1}</span>
                      <StatusIcon status={r.status} />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium">
                          {r.found_title || r.parsed.title || r.raw}
                        </span>
                        <span className="mt-0.5 block truncate text-xs text-muted-foreground">
                          {r.status === "error" && r.error
                            ? r.error
                            : [r.found_authors.slice(0, 3).join(", "), r.found_journal, r.found_year]
                                .filter(Boolean).join(" · ")}
                          {r.duplicate_of != null && ` · 与第 ${r.duplicate_of + 1} 条重复`}
                          {r.retracted && " · 已撤稿"}
                        </span>
                      </span>
                      <span className="hidden shrink-0 items-center gap-3 md:flex">
                        {r.source && (
                          <span className="rounded-md bg-muted px-1.5 py-0.5 text-[11px] font-medium text-muted-foreground">
                            {r.source}
                          </span>
                        )}
                        <span className="flex items-center gap-2">
                          <span className="h-1 w-16 overflow-hidden rounded-full bg-muted">
                            <span className={cn("block h-full rounded-full",
                              r.status === "verified" ? "bg-emerald-500"
                              : r.status === "partial" ? "bg-amber-500"
                              : r.status === "error" ? "bg-violet-500" : "bg-rose-500")}
                              style={{ width: `${Math.round(r.confidence * 100)}%` }} />
                          </span>
                          <span className="text-xs text-muted-foreground tabular-nums">{r.confidence.toFixed(2)}</span>
                        </span>
                        <span className="hidden gap-3 text-xs text-muted-foreground tabular-nums lg:flex">
                          <span>题名 {r.scores.title.toFixed(2)}</span>
                          <span>作者 {r.scores.author.toFixed(2)}</span>
                          <span>刊名 {r.scores.venue.toFixed(2)}</span>
                        </span>
                      </span>
                      <Badge variant={STATUS_META[r.status].variant}>{STATUS_META[r.status].label}</Badge>
                    </button>
                  </li>
                ))}
              </ul>
            </Card>
          </>
        )}

        {results.length === 0 && !running && (
          <p className="pt-6 text-center text-sm text-muted-foreground">
            粘贴参考文献后点「开始核查」，逐字段打分、给 DOI 和修正版。
            判定为未找到的条目不会生成修正版，避免把疑似条目当正确答案。
          </p>
        )}

        <Card className="overflow-hidden">
          <button className="flex w-full items-center justify-between px-5 py-3 text-left"
            onClick={() => setConsoleOpen((o) => !o)}>
            <span className="flex items-center gap-2 text-sm font-medium">
              <Terminal className="h-4 w-4 text-muted-foreground" />
              <span className={cn("h-2 w-2 rounded-full",
                running ? "animate-pulse bg-emerald-500" : "bg-muted-foreground/40")} />
              实时诊断日志
              <span className="text-xs text-muted-foreground tabular-nums">{logs.length} 行</span>
            </span>
            <ChevronDown className={cn("h-4 w-4 text-muted-foreground transition-transform", consoleOpen && "rotate-180")} />
          </button>
          {consoleOpen && (
            <div ref={logBoxRef}
              className="max-h-72 overflow-y-auto border-t border-white/10 bg-zinc-950 px-5 py-3 font-mono text-[11px] leading-relaxed text-zinc-300">
              {logs.length === 0 ? (
                <p className="text-zinc-500">暂无日志。开始核查后，这里实时打印每条的解析字段、API 请求与状态码、打分与判定。</p>
              ) : logs.map((line, i) => (
                <div key={i} className={cn("break-all whitespace-pre-wrap",
                  line.includes("429") || line.includes("限流") ? "text-amber-400"
                  : line.includes("失败") || line.includes("熔断") ? "text-rose-400"
                  : line.includes("verified") || line.includes("救援成功") ? "text-emerald-400" : undefined)}>
                  {line}
                </div>
              ))}
            </div>
          )}
        </Card>
      </main>

      {selected && (
        <DetailDrawer result={selected} onClose={() => setSelected(null)}
          onCopy={async (text) => { await navigator.clipboard.writeText(text); showToast("已复制"); }} />
      )}

      {toast && (
        <div className="fade-in fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full bg-foreground px-4 py-2 text-sm text-background shadow-lg">
          {toast}
        </div>
      )}
    </div>
  );
}

function DetailDrawer({ result: r, onClose, onCopy }: {
  result: CheckResult; onClose: () => void; onCopy: (text: string) => void;
}) {
  const rows = [
    { label: "题名", input: r.parsed.title, found: r.found_title, score: r.scores.title },
    { label: "作者", input: r.parsed.authors.join(", "), found: r.found_authors.join(", "), score: r.scores.author },
    { label: "刊名", input: r.parsed.journal, found: r.found_journal, score: r.scores.venue },
    { label: "年份", input: r.parsed.year?.toString() ?? "", found: r.found_year?.toString() ?? "", score: r.scores.year },
  ];
  return (
    <div className="fixed inset-0 z-40">
      <div className="absolute inset-0 bg-black/30 backdrop-blur-[2px]" onClick={onClose} />
      <aside className="drawer-in absolute top-0 right-0 flex h-full w-full max-w-xl flex-col bg-card shadow-2xl">
        <div className="flex items-start justify-between gap-4 border-b border-border/70 px-6 py-4">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <StatusIcon status={r.status} />
              <Badge variant={STATUS_META[r.status].variant}>{STATUS_META[r.status].label}</Badge>
              {r.source && <Badge variant="slate">{r.source}</Badge>}
              <span className="text-xs text-muted-foreground tabular-nums">
                置信度 {r.confidence.toFixed(2)}
              </span>
            </div>
            <h2 className="mt-2 text-base leading-snug font-semibold">
              {r.found_title || r.parsed.title || r.raw}
            </h2>
            {r.doi && (
              <div className="mt-2 flex items-center gap-2">
                <code className="rounded-md bg-muted px-2 py-1 font-mono text-xs">doi:{r.doi}</code>
                <button onClick={() => onCopy(r.doi)} className="text-muted-foreground hover:text-foreground" aria-label="复制 DOI">
                  <Copy className="h-3.5 w-3.5" />
                </button>
                <a href={`https://doi.org/${r.doi}`} target="_blank" rel="noreferrer"
                  className="text-muted-foreground hover:text-foreground" aria-label="打开 DOI">
                  <ExternalLink className="h-3.5 w-3.5" />
                </a>
              </div>
            )}
          </div>
          <Button variant="ghost" size="icon" onClick={onClose} aria-label="关闭">
            <X />
          </Button>
        </div>

        <div className="flex-1 space-y-6 overflow-y-auto px-6 py-5">
          <section>
            <h3 className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">原始输入</h3>
            <p className="rounded-xl bg-muted/60 p-4 text-sm leading-relaxed break-words">{r.raw}</p>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">逐字段对比</h3>
            {rows.map((row) => (
              <div key={row.label} className="rounded-xl border border-border/70 p-4">
                <div className="mb-2 flex items-center justify-between">
                  <span className="text-xs font-medium text-muted-foreground">{row.label}</span>
                  <span className={cn("text-xs font-medium tabular-nums",
                    row.score >= 0.93 ? "text-emerald-600 dark:text-emerald-400"
                    : row.score >= 0.8 ? "text-amber-600 dark:text-amber-400"
                    : "text-rose-600 dark:text-rose-400")}>
                    {row.score.toFixed(2)}
                  </span>
                </div>
                <p className="text-sm break-words text-muted-foreground line-through decoration-rose-300 decoration-1 dark:decoration-rose-500/60">
                  {row.input || "（未解析出）"}
                </p>
                <p className="mt-1 text-sm font-medium break-words">{row.found || "（数据库无此字段）"}</p>
              </div>
            ))}
          </section>

          {r.author_pairs.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">作者逐个配对</h3>
              <ul className="space-y-1.5 text-sm">
                {r.author_pairs.map((p, i) => (
                  <li key={i} className="flex items-center gap-2">
                    {p.matched_author || p.note
                      ? <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
                      : <XCircle className="h-4 w-4 shrink-0 text-rose-500" />}
                    <span>{p.input_author}<span className="text-muted-foreground"> → </span>
                      {p.matched_author || p.note || "未匹配"}</span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          {r.mismatches.length > 0 && (
            <section>
              <h3 className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">差异说明</h3>
              <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                {r.mismatches.map((m, i) => <li key={i}>{m}</li>)}
              </ul>
            </section>
          )}

          {r.corrected_reference ? (
            <section>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-xs font-medium tracking-wide text-muted-foreground uppercase">GB/T 7714 修正版</h3>
                <Button variant="secondary" size="sm" onClick={() => onCopy(r.corrected_reference)}>
                  <Copy /> 一键复制修正版
                </Button>
              </div>
              <p className="rounded-xl bg-emerald-50/70 p-4 text-sm leading-relaxed break-words dark:bg-emerald-500/10">
                {r.corrected_reference}
              </p>
            </section>
          ) : r.status === "error" ? (
            <p className="rounded-xl bg-violet-50 p-4 text-sm text-violet-700 dark:bg-violet-500/10 dark:text-violet-400">
              这条是请求异常（限流/超时/熔断），不是文献不存在。原因：{r.error || "见诊断日志"}。稍后重新核查即可。
            </p>
          ) : r.status === "not_found" ? (
            <p className="rounded-xl bg-rose-50 p-4 text-sm text-rose-700 dark:bg-rose-500/10 dark:text-rose-400">
              未找到可靠匹配，不生成修正版——请人工核对这条文献是否真实存在，中文期刊可再查知网/万方。
            </p>
          ) : null}
        </div>
      </aside>
    </div>
  );
}
