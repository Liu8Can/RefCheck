/**
 * HTTP 基础层、限流器与熔断器（与 Python 版 clients/base.py 等价）。
 *
 * 韧性规则（源于 65 条实测 31 条误判未找到）：
 * - 429 是限流不是故障：尊重 Retry-After，指数退避重试最多 3 次，
 *   且不计入熔断统计——把 429 当失败会连挂整批跳过，条目全变 0 分。
 * - 每数据源有最小请求间隔限流器，并发再高也不会瞬时打爆接口。
 * - 熔断只统计真故障（超时/连接失败/5xx），阈值 5，30 秒后半开恢复。
 * - Crossref / OpenAlex 带 mailto 进入 polite pool，限流额度更高。
 *
 * 浏览器环境注意：User-Agent 头由浏览器管理、不可设置，会被静默忽略，
 * polite pool 靠 URL 里的 mailto 参数生效，不受影响。
 */
import type { DatabaseId } from "./types";

export const CONTACT_MAILTO = "refcheck@users.noreply.github.com";
export const USER_AGENT = `RefCheck/3.0 (local desktop tool; mailto:${CONTACT_MAILTO})`;

/** 数据源真故障（超时、连接失败、5xx），计入熔断统计。 */
export class ProviderError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ProviderError";
  }
}

const sleep = (ms: number) =>
  new Promise<void>((resolve) => setTimeout(resolve, ms));

/** 每数据源最小请求间隔（串行预约时间槽）。 */
export class RateLimiter {
  private nextAt = 0;

  constructor(private minIntervalMs: number) {}

  async wait(): Promise<void> {
    const now = Date.now();
    const start = Math.max(now, this.nextAt);
    this.nextAt = start + this.minIntervalMs;
    const delay = start - now;
    if (delay > 0) await sleep(delay);
  }
}

/**
 * 各数据源礼貌间隔（毫秒）：Crossref polite pool 约 50 req/s，
 * OpenAlex 约 10 req/s，Semantic Scholar 无 key 约 1 req/s，PubMed 3 req/s。
 */
export const PROVIDER_INTERVALS_MS: Record<DatabaseId, number> = {
  crossref: 120,
  openalex: 200,
  europepmc: 120,
  semanticscholar: 350,
  pubmed: 350,
};

export interface HttpClientOptions {
  timeoutSeconds?: number;
  retries?: number;
  onLog?: (message: string) => void;
  /** 可注入 fetch 以便测试模拟超时/限流，无需真实网络 */
  fetchFn?: typeof fetch;
}

export class HttpClient {
  onLog?: (message: string) => void;
  private timeoutMs: number;
  private retries: number;
  private fetchFn: typeof fetch;
  private limiters: Record<DatabaseId, RateLimiter>;

  constructor(options: HttpClientOptions = {}) {
    this.timeoutMs = (options.timeoutSeconds ?? 15) * 1000;
    this.retries = options.retries ?? 3;
    this.onLog = options.onLog;
    this.fetchFn = options.fetchFn ?? fetch;
    this.limiters = Object.fromEntries(
      Object.entries(PROVIDER_INTERVALS_MS).map(([pid, ms]) => [
        pid,
        new RateLimiter(ms),
      ]),
    ) as Record<DatabaseId, RateLimiter>;
  }

  private log(message: string): void {
    this.onLog?.(message);
  }

  /**
   * GET JSON。400/404 返回 null（查无此条目是正常结果）；
   * 429 退避重试耗尽也返回 null（不触发熔断，条目进串行补查）；
   * 其余真故障重试耗尽抛 ProviderError。
   */
  async getJson<T = unknown>(
    url: string,
    provider?: DatabaseId,
  ): Promise<T | null> {
    const limiter = provider ? this.limiters[provider] : undefined;
    let lastErr: Error | null = null;
    for (let attempt = 0; attempt <= this.retries; attempt++) {
      if (limiter) await limiter.wait();
      try {
        const resp = await this.fetchFn(url, {
          headers: { "User-Agent": USER_AGENT, Accept: "application/json" },
          signal: AbortSignal.timeout(this.timeoutMs),
        });
        if (resp.ok) {
          this.log(`GET ${url.slice(0, 160)} → ${resp.status}`);
          return (await resp.json()) as T;
        }
        this.log(`GET ${url.slice(0, 160)} → HTTP ${resp.status}`);
        lastErr = new Error(`HTTP Error ${resp.status}`);
        if (resp.status === 400 || resp.status === 404) {
          return null; // 查无此条目是正常结果，不计失败
        }
        if (resp.status === 429) {
          const retryAfter = resp.headers.get("Retry-After");
          const parsed = retryAfter ? Number(retryAfter) : NaN;
          let waitSec = Number.isFinite(parsed)
            ? parsed
            : 2.0 * 2 ** attempt;
          waitSec = Math.min(waitSec, 12.0) + Math.random() * 0.5;
          this.log(
            `${provider || "数据源"} 限流 429，等待 ${waitSec.toFixed(1)} 秒重试` +
              `（第 ${attempt + 1} 次）`,
          );
          if (attempt < this.retries) {
            await sleep(waitSec * 1000);
            continue;
          }
          // 限流重试耗尽：返回空候选而非故障，不触发熔断，
          // 条目会进入串行补查通道
          this.log(`${provider || "数据源"} 限流重试耗尽，本条暂跳过该源`);
          return null;
        }
        await sleep(1000 * (attempt + 1));
      } catch (e) {
        // 超时、连接重置、DNS 等真故障
        lastErr = e instanceof Error ? e : new Error(String(e));
        this.log(`GET ${url.slice(0, 160)} → 失败：${lastErr.message}`);
        await sleep(1000 * (attempt + 1));
      }
    }
    throw new ProviderError(lastErr ? lastErr.message : "unknown error");
  }
}

/** 按数据源统计连续真故障；达阈值熔断，冷却后半开恢复。 */
export class CircuitBreaker {
  private failures = new Map<string, number>();
  private brokenAt = new Map<string, number>();

  constructor(
    private threshold = 5,
    private cooldownMs = 30_000,
  ) {}

  isBroken(provider: string): boolean {
    const brokenAt = this.brokenAt.get(provider);
    if (brokenAt === undefined) return false;
    if (Date.now() - brokenAt >= this.cooldownMs) {
      // 半开：允许再试，失败计数清零重新统计
      this.brokenAt.delete(provider);
      this.failures.set(provider, 0);
      return false;
    }
    return true;
  }

  recordSuccess(provider: string): void {
    this.failures.set(provider, 0);
    this.brokenAt.delete(provider);
  }

  /** 记录一次真故障；返回 true 表示本次触发熔断。 */
  recordFailure(provider: string): boolean {
    const count = (this.failures.get(provider) ?? 0) + 1;
    this.failures.set(provider, count);
    if (count >= this.threshold && !this.brokenAt.has(provider)) {
      this.brokenAt.set(provider, Date.now());
      return true;
    }
    return false;
  }

  get brokenProviders(): string[] {
    const now = Date.now();
    return [...this.brokenAt.entries()]
      .filter(([, at]) => now - at < this.cooldownMs)
      .map(([p]) => p)
      .sort();
  }
}
