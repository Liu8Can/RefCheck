/**
 * 两轮漏斗式批量核查引擎（与 Python 版 engine/verify.py 等价，
 * 不含 SQLite 缓存——Next.js 侧如需缓存由调用方在 verifyBatch 外层做）。
 *
 * 第一轮：并发（默认 8）依次查 Crossref / OpenAlex / Europe PMC，
 *         题名分 >= 0.98 提前收工。
 * 第二轮：仅对 partial / not_found / error 补查 Semantic Scholar / PubMed。
 * 第三轮（救援）：仍为 not_found/error 且一个候选都没拿到的条目，
 *         串行逐条重查全部数据源——限流/熔断造成的假阴性在这里翻案，
 *         绝不把「接口没回话」判成「文献不存在」。
 * 异常（error）与未找到（not_found）严格区分：零候选且有请求报错 = error。
 */
import { CircuitBreaker, HttpClient, ProviderError } from "./http";
import { PROVIDER_LABELS, PROVIDERS, type Provider } from "./providers";
import {
  buildCorrected,
  markDuplicates,
  scoreCandidate,
  verdict,
  type ScoredCandidate,
} from "./scoring";
import {
  DEFAULT_VERIFY_OPTIONS,
  makeCheckResult,
  type Candidate,
  type CheckResult,
  type DatabaseId,
  type ParsedReference,
  type ProgressEvent,
  type VerifyOptions,
} from "./types";

export const EARLY_EXIT_TITLE_SCORE = 0.98;

interface BestMatch {
  candidate: Candidate | null;
  confidence: number;
  scored: ScoredCandidate | null;
  errors: string[];
}

export interface VerifyEngineDeps {
  providers?: Partial<Record<DatabaseId, Provider>>;
  http?: HttpClient;
  onLog?: (line: string) => void;
}

export class VerifyEngine {
  private options: Required<Omit<VerifyOptions, "signal">>;
  private providers: Record<DatabaseId, Provider>;
  private http: HttpClient;
  private breaker: CircuitBreaker;
  private onLog?: (line: string) => void;
  private cancelled = false;

  constructor(options: VerifyOptions = {}, deps: VerifyEngineDeps = {}) {
    this.options = { ...DEFAULT_VERIFY_OPTIONS, ...options };
    this.providers = { ...PROVIDERS, ...deps.providers };
    this.onLog = deps.onLog;
    this.http =
      deps.http ??
      new HttpClient({
        timeoutSeconds: this.options.timeout_seconds,
        onLog: (m) => this.log(m),
      });
    if (!this.http.onLog) this.http.onLog = (m) => this.log(m);
    this.breaker = new CircuitBreaker(
      this.options.circuit_breaker_threshold,
    );
    if (options.signal) {
      if (options.signal.aborted) this.cancelled = true;
      options.signal.addEventListener("abort", () => this.stop(), {
        once: true,
      });
    }
  }

  stop(): void {
    this.cancelled = true;
  }

  private log(message: string): void {
    if (!this.onLog) return;
    const stamp = new Date().toTimeString().slice(0, 8);
    this.onLog(`[${stamp}] ${message}`);
  }

  // ---------------------------------------------------------- 单条核查

  private async queryProviders(
    ref: ParsedReference,
    providerIds: DatabaseId[],
  ): Promise<BestMatch> {
    let best: (ScoredCandidate & { candidate: Candidate }) | null = null;
    const errors: string[] = [];
    for (const pid of providerIds) {
      if (this.cancelled) break;
      if (this.breaker.isBroken(pid)) {
        errors.push(`${PROVIDER_LABELS[pid] ?? pid} 已熔断跳过`);
        continue;
      }
      const provider = this.providers[pid];
      if (!provider) continue;
      let candidates: Candidate[];
      try {
        candidates = await provider(ref, this.http);
        this.breaker.recordSuccess(pid);
      } catch (e) {
        if (!(e instanceof ProviderError)) throw e;
        if (this.breaker.recordFailure(pid)) {
          this.log(
            `${PROVIDER_LABELS[pid] ?? pid} 连续故障，已熔断 30 秒（${e.message}）`,
          );
        }
        errors.push(`${PROVIDER_LABELS[pid] ?? pid} 请求失败：${e.message}`);
        continue;
      }
      for (const cand of candidates) {
        if (!cand.title) continue;
        const scored = scoreCandidate(ref, cand);
        if (!best || scored.confidence > best.confidence) {
          best = { candidate: cand, ...scored };
        }
      }
      if (best && best.scores.title >= EARLY_EXIT_TITLE_SCORE) break;
    }
    if (!best) {
      return { candidate: null, confidence: 0, scored: null, errors };
    }
    const { candidate, ...scored } = best;
    return { candidate, confidence: scored.confidence, scored, errors };
  }

  private toResult(
    index: number,
    ref: ParsedReference,
    best: BestMatch,
  ): CheckResult {
    const result = makeCheckResult({ index, raw: ref.raw, parsed: ref });
    const cand = best.candidate;
    if (!cand || !best.scored) {
      if (best.errors.length > 0) {
        // 请求/限流/熔断导致的失败绝不伪装成未找到
        result.status = "error";
        result.error = best.errors.join("；");
        result.mismatches = best.errors;
      } else {
        result.mismatches = ["所有启用的数据库均未返回候选记录"];
      }
      return result;
    }
    const status = verdict(ref, cand, best.scored.scores);
    result.status = status;
    result.confidence = best.confidence;
    result.scores = best.scored.scores;
    result.author_pairs = best.scored.author_pairs;
    result.source = cand.source;
    result.doi = cand.doi;
    result.found_title = cand.title;
    result.found_authors = cand.authors;
    result.found_year = cand.year;
    result.found_journal = cand.journal;
    result.url = cand.url;
    result.mismatches = [...best.scored.mismatches, ...best.errors];
    result.retracted = cand.retracted;
    result.corrected_reference = buildCorrected(ref, cand, status);
    return result;
  }

  async checkOne(
    index: number,
    ref: ParsedReference,
    rescue = false,
  ): Promise<CheckResult> {
    if (!rescue) {
      this.log(
        `#${index + 1} 解析 → 题名='${ref.title}' 作者=[${ref.authors
          .map((a) => `'${a}'`)
          .join(", ")}] 刊名='${ref.journal}' 年份=${ref.year} DOI=${ref.doi || "-"}`,
      );
    }
    if (!ref.title && !ref.doi) {
      return makeCheckResult({
        index,
        raw: ref.raw,
        parsed: ref,
        status: "error",
        error: "无法从这条参考文献中解析出题名",
      });
    }

    if (rescue) {
      // 救援轮：全部数据源串行重查，不受熔断影响（已冷却）
      const allIds = [
        ...this.options.databases,
        ...this.options.second_round_databases.filter(
          (p) => !this.options.databases.includes(p),
        ),
      ];
      return this.toResult(index, ref, await this.queryProviders(ref, allIds));
    }

    let result = this.toResult(
      index,
      ref,
      await this.queryProviders(ref, [...this.options.databases]),
    );
    if (
      (result.status === "partial" ||
        result.status === "not_found" ||
        result.status === "error") &&
      !this.cancelled
    ) {
      const extraIds = this.options.second_round_databases.filter(
        (p) => !this.options.databases.includes(p),
      );
      if (extraIds.length > 0) {
        const best2 = await this.queryProviders(ref, extraIds);
        if (best2.candidate && best2.confidence > result.confidence) {
          result = this.toResult(index, ref, best2);
        }
      }
    }
    return result;
  }

  // ---------------------------------------------------------- 批量核查

  async runBatch(
    refs: ParsedReference[],
    onProgress?: (event: ProgressEvent) => void,
  ): Promise<CheckResult[]> {
    this.cancelled = false;
    const total = refs.length;
    const results: (CheckResult | null)[] = new Array(total).fill(null);
    let done = 0;
    const started = Date.now();
    this.log(
      `开始核查 ${total} 条，并发 ${this.options.concurrency}，` +
        `第一轮 [${this.options.databases
          .map((p) => `'${PROVIDER_LABELS[p] ?? p}'`)
          .join(", ")}]`,
    );

    const emit = (logLine = "") => {
      if (!onProgress) return;
      const elapsed = (Date.now() - started) / 1000;
      const eta = done ? (elapsed / done) * (total - done) : null;
      onProgress({
        done,
        total,
        eta_seconds: eta !== null ? Math.round(eta * 10) / 10 : null,
        circuit_broken: this.breaker.brokenProviders,
        log: logLine,
      });
    };

    // 并发池（等价 ThreadPoolExecutor + as_completed 的完成即报进度）
    const workers = Math.max(1, Math.min(this.options.concurrency, total || 1));
    let next = 0;
    const worker = async () => {
      while (next < total) {
        const i = next++;
        try {
          results[i] = await this.checkOne(i, refs[i]);
        } catch (e) {
          results[i] = makeCheckResult({
            index: i,
            raw: refs[i].raw,
            parsed: refs[i],
            status: "error",
            error: e instanceof Error ? e.message : String(e),
          });
        }
        done += 1;
        const r = results[i]!;
        emit(
          `第 ${i + 1} 条 ${r.status}` + (r.source ? `（${r.source}）` : ""),
        );
      }
    };
    await Promise.all(
      Array.from({ length: workers }, () => worker()),
    );

    // 救援轮：not_found/error 且零候选（疑似限流/熔断假阴性）串行重查
    const rescueIdx = results
      .filter(
        (r): r is CheckResult =>
          r !== null &&
          (r.status === "not_found" || r.status === "error") &&
          !r.found_title,
      )
      .map((r) => r.index);
    if (rescueIdx.length > 0 && !this.cancelled) {
      this.log(
        `救援补查：${rescueIdx.length} 条未拿到候选，串行逐条重查全部数据源`,
      );
      for (const i of rescueIdx) {
        if (this.cancelled) break;
        const rescued = await this.checkOne(i, refs[i], true);
        if (
          (rescued.status !== "not_found" && rescued.status !== "error") ||
          rescued.found_title
        ) {
          results[i] = rescued;
          this.log(`第 ${i + 1} 条救援成功 → ${rescued.status}`);
        }
        emit(`救援补查第 ${i + 1} 条 → ${results[i]!.status}`);
      }
    }

    const final = results
      .filter((r): r is CheckResult => r !== null)
      .sort((a, b) => a.index - b.index);
    markDuplicates(final);
    const counts: Record<string, number> = {};
    for (const r of final) counts[r.status] = (counts[r.status] ?? 0) + 1;
    this.log(
      `核查完成：已验证 ${counts.verified ?? 0}，` +
        `部分匹配 ${counts.partial ?? 0}，` +
        `未找到 ${counts.not_found ?? 0}，异常 ${counts.error ?? 0}，` +
        `耗时 ${((Date.now() - started) / 1000).toFixed(1)} 秒`,
    );
    return final;
  }
}

/**
 * 批量核查入口。
 * @param refs parseReferences 的输出
 * @param options 数据源/并发/超时/熔断阈值，缺省与 Python 版一致
 * @param onLog 实时诊断日志行（带时间戳）
 * @param onProgress 进度事件（done/total/eta/熔断源/日志行）
 */
export async function verifyBatch(
  refs: ParsedReference[],
  options: VerifyOptions = {},
  onLog?: (line: string) => void,
  onProgress?: (event: ProgressEvent) => void,
): Promise<CheckResult[]> {
  const engine = new VerifyEngine(options, { onLog });
  return engine.runBatch(refs, onProgress);
}
