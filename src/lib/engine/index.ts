/**
 * RefCheck 核查引擎（TypeScript 移植版，零第三方依赖，Node 内置 fetch）。
 *
 * 主入口：
 *   parseReferences(text)                         文本 → ParsedReference[]
 *   verifyBatch(refs, options, onLog, onProgress) 批量核查 → CheckResult[]
 *   exportResults(results, format)                CSV/GB/T修正版/BibTeX/JSON
 */
export * from "./types";
export {
  cleanTitle,
  parseReference,
  parseReferences,
  parseBibtex,
  parseRis,
  splitAuthors,
} from "./parsers";
export {
  VERIFIED_TITLE_THRESHOLD,
  PARTIAL_TITLE_THRESHOLD,
  JOURNAL_ABBREVIATIONS,
  normalize,
  similarity,
  sequenceRatio,
  journalSimilarity,
  authorSurname,
  authorFieldScore,
  yearFieldScore,
  scoreCandidate,
  verdict,
  formatAuthorsGbt,
  buildCorrected,
  markDuplicates,
  type ScoredCandidate,
} from "./scoring";
export {
  CONTACT_MAILTO,
  USER_AGENT,
  PROVIDER_INTERVALS_MS,
  ProviderError,
  RateLimiter,
  HttpClient,
  CircuitBreaker,
  type HttpClientOptions,
} from "./http";
export {
  PROVIDER_LABELS,
  PROVIDERS,
  searchCrossref,
  searchOpenalex,
  searchEuropepmc,
  searchSemanticscholar,
  searchPubmed,
  type Provider,
} from "./providers";
export {
  EARLY_EXIT_TITLE_SCORE,
  VerifyEngine,
  verifyBatch,
  type VerifyEngineDeps,
} from "./verify";
export {
  STATUS_LABELS,
  EXPORTERS,
  exportCsv,
  exportCorrected,
  exportBibtex,
  exportJson,
  exportResults,
} from "./exporters";
