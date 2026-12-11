/**
 * 前后端通信契约（与 backend/refcheck/models.py 一一对应）。
 * PyWebView 通过 window.pywebview.api 暴露后端方法，全部返回 JSON 可序列化对象。
 */

export type Status = "verified" | "partial" | "not_found" | "error";

export type DatabaseId =
  | "crossref"
  | "openalex"
  | "europepmc"
  | "semanticscholar"
  | "pubmed";

export interface ParsedReference {
  raw: string;
  authors: string[];
  title: string;
  journal: string;
  year: number | null;
  volume: string;
  issue: string;
  pages: string;
  volume_issue_pages: string;
  doi: string;
  doc_type: string;
}

export interface AuthorPair {
  input_author: string;
  matched_author: string; // 空字符串表示未匹配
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
  /** not_found 时恒为空字符串（防二次幻觉红线） */
  corrected_reference: string;
  error: string;
  from_cache: boolean;
}

export interface VerifyOptions {
  databases: DatabaseId[];
  second_round_databases: DatabaseId[];
  concurrency: number; // 默认 8
  timeout_seconds: number;
  circuit_breaker_threshold: number;
}

export interface ProgressEvent {
  done: number;
  total: number;
  eta_seconds: number | null;
  /** 本轮已熔断跳过的数据源，前端据此弹 Toast */
  circuit_broken: string[];
  /** 实时诊断日志行 */
  log?: string;
}

export type ExportFormat = "csv" | "gbt7714" | "bibtex" | "json";

/** PyWebView 注入的后端 API 面（第 3 步在 app.py 中实现）。 */
export interface RefCheckApi {
  /** 粘贴文本预解析：返回条目数与解析结果，供胶囊提示与预览 */
  parse_preview(text: string): Promise<ParsedReference[]>;
  /** 打开系统文件对话框导入 .txt/.md/.docx/.bib/.ris，返回解析结果 */
  import_file(): Promise<ParsedReference[]>;
  /** 启动批量核查；进度经 window.__refcheck_progress 回调推送 */
  verify(refs: ParsedReference[], options: VerifyOptions): Promise<CheckResult[]>;
  /** 随时停止当前核查 */
  stop(): Promise<void>;
  /** 导出结果到用户选择的文件，返回保存路径 */
  export_results(results: CheckResult[], format: ExportFormat): Promise<string>;
  /** 复制文本到系统剪贴板（DOI 一键复制） */
  copy_to_clipboard(text: string): Promise<void>;
}

declare global {
  interface Window {
    pywebview?: { api: RefCheckApi };
    __refcheck_progress?: (event: ProgressEvent) => void;
  }
}
