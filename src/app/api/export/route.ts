import { exportResults, type CheckResult, type ExportFormat } from "@/lib/engine";

const FILES: Record<ExportFormat, { name: string; type: string }> = {
  csv: { name: "核查结果.csv", type: "text/csv; charset=utf-8" },
  gbt7714: { name: "修正版参考文献.txt", type: "text/plain; charset=utf-8" },
  bibtex: { name: "参考文献.bib", type: "text/plain; charset=utf-8" },
  json: { name: "核查结果.json", type: "application/json; charset=utf-8" },
};

export async function POST(req: Request) {
  const { results, format } = (await req.json()) as {
    results: CheckResult[];
    format: ExportFormat;
  };
  const meta = FILES[format] ?? FILES.csv;
  const body = exportResults(results ?? [], format);
  return new Response(format === "csv" ? "\ufeff" + body : body, {
    headers: {
      "Content-Type": meta.type,
      "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(meta.name)}`,
    },
  });
}
