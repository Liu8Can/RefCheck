/**
 * 多格式导出：CSV / GB/T 7714 修正版 / BibTeX / JSON。
 * 与 Python 版 exporters.py 等价。
 * 修正版与 BibTeX 自动跳过 not_found 条目（防二次幻觉红线在导出层再守一次）。
 */
import type { CheckResult, ExportFormat, Status } from "./types";

export const STATUS_LABELS: Record<Status, string> = {
  verified: "已验证",
  partial: "部分匹配",
  not_found: "未找到",
  error: "解析失败",
};

function csvCell(value: string | number): string {
  const s = String(value);
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

export function exportCsv(results: CheckResult[]): string {
  const rows: string[][] = [
    [
      "序号", "状态", "置信度", "题名分", "作者分", "刊名分", "年份分",
      "原始参考文献", "解析题名", "匹配题名", "匹配作者", "匹配年份",
      "匹配刊名", "DOI", "来源", "差异说明", "作者配对", "撤稿",
      "重复于", "修正版参考文献",
    ],
  ];
  for (const r of results) {
    rows.push([
      String(r.index + 1),
      STATUS_LABELS[r.status] ?? r.status,
      r.confidence.toFixed(3),
      r.scores.title.toFixed(3),
      r.scores.author.toFixed(3),
      r.scores.venue.toFixed(3),
      r.scores.year.toFixed(3),
      r.raw,
      r.parsed.title,
      r.found_title,
      r.found_authors.join("; "),
      r.found_year ? String(r.found_year) : "",
      r.found_journal,
      r.doi,
      r.source,
      r.mismatches.join("；"),
      r.author_pairs
        .map((p) => `${p.input_author} → ${p.matched_author || "未匹配"}`)
        .join("；"),
      r.retracted ? "是" : "",
      r.duplicate_of !== null ? String(r.duplicate_of + 1) : "",
      r.corrected_reference,
    ]);
  }
  // Python csv.writer 默认 \r\n 行尾
  return rows.map((row) => row.map(csvCell).join(",")).join("\r\n") + "\r\n";
}

export function exportCorrected(results: CheckResult[]): string {
  const lines: string[] = [];
  let n = 0;
  for (const r of results) {
    if (r.status === "not_found" || !r.corrected_reference) continue;
    n += 1;
    lines.push(`[${n}] ${r.corrected_reference}`);
  }
  return lines.length > 0 ? lines.join("\n") + "\n" : "";
}

function bibtexKey(r: CheckResult): string {
  let surname = "";
  if (r.found_authors.length > 0) {
    const first = r.found_authors[0];
    surname = first ? (first.split(",")[0].split(/\s+/).pop() ?? "") : "";
  }
  surname = surname.replace(/[^A-Za-z]/g, "").toLowerCase() || "ref";
  return `${surname}${r.found_year ?? ""}_${r.index + 1}`;
}

export function exportBibtex(results: CheckResult[]): string {
  const entries: string[] = [];
  for (const r of results) {
    if (r.status === "not_found" || !r.found_title) continue;
    const fields: Array<[string, string]> = [
      ["title", r.found_title],
      ["author", r.found_authors.join(" and ")],
      ["journal", r.found_journal],
      ["year", r.found_year ? String(r.found_year) : ""],
      ["doi", r.doi],
    ];
    const body = fields
      .filter(([, v]) => v)
      .map(([k, v]) => `  ${k} = {${v}}`)
      .join(",\n");
    entries.push(`@article{${bibtexKey(r)},\n${body}\n}`);
  }
  return entries.length > 0 ? entries.join("\n\n") + "\n" : "";
}

export function exportJson(results: CheckResult[]): string {
  return JSON.stringify(results, null, 2);
}

export const EXPORTERS: Record<
  ExportFormat,
  { export: (results: CheckResult[]) => string; filename: string }
> = {
  csv: { export: exportCsv, filename: "核查结果.csv" },
  gbt7714: { export: exportCorrected, filename: "修正版参考文献.txt" },
  bibtex: { export: exportBibtex, filename: "references.bib" },
  json: { export: exportJson, filename: "核查结果.json" },
};

/** 按格式导出为字符串（下载/落盘由调用方处理）。 */
export function exportResults(
  results: CheckResult[],
  format: ExportFormat,
): string {
  return EXPORTERS[format].export(results);
}
