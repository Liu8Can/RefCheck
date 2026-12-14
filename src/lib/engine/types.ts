/**
 * RefCheck 核查引擎共享类型。
 * 字段名与 Python 版 models.py 的 to_dict() 完全一致（snake_case），
 * JSON 导出与 v3 前端契约可直接互通。
 */

export type Status = "verified" | "partial" | "not_found" | "error";

export type DatabaseId =
  | "crossref"
  | "openalex"
  | "europepmc"
  | "semanticscholar"
  | "pubmed";

/** 一条参考文献解析后的标准字段。 */
export interface ParsedReference {
  raw: string;
  authors: string[];
  title: string;
  journal: string;
  year: number | null;
  volume: string;
  issue: string;
  pages: string;
  doi: string;
  doc_type: string;
  /** 卷(期): 页码 组合串，与 Python property 等价 */
  volume_issue_pages: string;
}

/** 某个学术数据库返回的一条候选记录。 */
export interface Candidate {
  title: string;
  authors: string[];
  journal: string;
  year: number | null;
  volume: string;
  issue: string;
  pages: string;
  doi: string;
  url: string;
  source: string;
  retracted: boolean;
}

export interface AuthorPair {
  input_author: string;
  /** 空字符串表示未匹配 */
  matched_author: string;
  note: string;
}

export interface FieldScores {
  title: number;
  author: number;
  venue: number;
  year: number;
}

export interface CheckResult {
  index: number;
  raw: string;
  parsed: ParsedReference;
  status: Status;
  confidence: number;
  scores: FieldScores;
  author_pairs: AuthorPair[];
  source: string;
  doi: string;
  found_title: string;
  found_authors: string[];
  found_year: number | null;
  found_journal: string;
  url: string;
  mismatches: string[];
  retracted: boolean;
  duplicate_of: number | null;
  /** not_found 时恒为空（防二次幻觉红线） */
  corrected_reference: string;
  error: string;
  from_cache: boolean;
}

export interface VerifyOptions {
  databases?: DatabaseId[];
  second_round_databases?: DatabaseId[];
  concurrency?: number;
  timeout_seconds?: number;
  circuit_breaker_threshold?: number;
  /** 外部取消信号（等价 Python 版 engine.stop()） */
  signal?: AbortSignal;
}

export interface ProgressEvent {
  done: number;
  total: number;
  eta_seconds: number | null;
  /** 已熔断跳过的数据源，前端据此弹 Toast */
  circuit_broken: string[];
  /** 本次事件附带的日志行（前端日志面板实时追加） */
  log: string;
}

export type ExportFormat = "csv" | "gbt7714" | "bibtex" | "json";

export const DEFAULT_VERIFY_OPTIONS: Required<
  Omit<VerifyOptions, "signal">
> = {
  databases: ["crossref", "openalex", "europepmc"],
  second_round_databases: ["semanticscholar", "pubmed"],
  concurrency: 8,
  timeout_seconds: 15,
  circuit_breaker_threshold: 5,
};

export function volumeIssuePages(
  volume: string,
  issue: string,
  pages: string,
): string {
  let out = volume;
  if (issue) out += `(${issue})`;
  if (pages) out += out ? `: ${pages}` : pages;
  return out;
}

export function makeParsedReference(
  partial: Partial<ParsedReference> & { raw: string },
): ParsedReference {
  const ref: ParsedReference = {
    authors: [],
    title: "",
    journal: "",
    year: null,
    volume: "",
    issue: "",
    pages: "",
    doi: "",
    doc_type: "",
    volume_issue_pages: "",
    ...partial,
  };
  ref.volume_issue_pages = volumeIssuePages(ref.volume, ref.issue, ref.pages);
  return ref;
}

export function makeCandidate(
  partial: Partial<Candidate> & { title: string },
): Candidate {
  return {
    authors: [],
    journal: "",
    year: null,
    volume: "",
    issue: "",
    pages: "",
    doi: "",
    url: "",
    source: "",
    retracted: false,
    ...partial,
  };
}

export function makeCheckResult(
  partial: Partial<CheckResult> &
    Pick<CheckResult, "index" | "raw" | "parsed">,
): CheckResult {
  return {
    status: "not_found",
    confidence: 0,
    scores: { title: 0, author: 0, venue: 0, year: 0 },
    author_pairs: [],
    source: "",
    doi: "",
    found_title: "",
    found_authors: [],
    found_year: null,
    found_journal: "",
    url: "",
    mismatches: [],
    retracted: false,
    duplicate_of: null,
    corrected_reference: "",
    error: "",
    from_cache: false,
    ...partial,
  };
}
