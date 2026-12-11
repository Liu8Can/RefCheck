"""两轮漏斗式批量核查引擎。

第一轮：并发（默认 8）依次查 Crossref / OpenAlex / Europe PMC，
        题名分 >= 0.98 提前收工。
第二轮：仅对 partial / not_found 补查 Semantic Scholar / PubMed。
第三轮（救援）：仍为 not_found 且一个候选都没拿到的条目，
        串行逐条重查全部数据源——限流/熔断造成的假阴性在这里翻案，
        绝不把「接口没回话」判成「文献不存在」。
全程日志回调（前端日志面板 + 本地日志文件）、随时停止、SQLite 缓存。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from ..clients.base import CircuitBreaker, HttpClient, ProviderError
from ..clients.providers import PROVIDER_LABELS, PROVIDERS, Provider
from ..models import (
    Candidate,
    CheckResult,
    ParsedReference,
    ProgressEvent,
    VerifyOptions,
)
from ..storage.cache import ResultCache
from .scoring import build_corrected, mark_duplicates, score_candidate, verdict

EARLY_EXIT_TITLE_SCORE = 0.98


class VerifyEngine:
    def __init__(
        self,
        options: VerifyOptions | None = None,
        cache: ResultCache | None = None,
        providers: dict[str, Provider] | None = None,
        http: HttpClient | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.options = options or VerifyOptions()
        self.cache = cache
        self.providers = providers or PROVIDERS
        self.on_log = on_log
        self.http = http or HttpClient(
            timeout=self.options.timeout_seconds, on_log=self._log
        )
        if self.http.on_log is None:
            self.http.on_log = self._log
        self.breaker = CircuitBreaker(self.options.circuit_breaker_threshold)
        self._cancel = threading.Event()

    def stop(self) -> None:
        self._cancel.set()

    def _log(self, message: str) -> None:
        if self.on_log:
            stamp = time.strftime("%H:%M:%S")
            self.on_log(f"[{stamp}] {message}")

    # ------------------------------------------------------------ 单条核查

    def _query_providers(
        self, ref: ParsedReference, provider_ids: list[str]
    ) -> tuple[Candidate | None, float, object, list, list[str], list[str]]:
        best: tuple | None = None
        errors: list[str] = []
        for pid in provider_ids:
            if self._cancel.is_set():
                break
            if self.breaker.is_broken(pid):
                errors.append(f"{PROVIDER_LABELS.get(pid, pid)} 已熔断跳过")
                continue
            provider = self.providers.get(pid)
            if provider is None:
                continue
            try:
                candidates = provider(ref, self.http)
                self.breaker.record_success(pid)
            except ProviderError as exc:
                if self.breaker.record_failure(pid):
                    self._log(
                        f"{PROVIDER_LABELS.get(pid, pid)} 连续故障，"
                        f"已熔断 30 秒（{exc}）"
                    )
                errors.append(f"{PROVIDER_LABELS.get(pid, pid)} 请求失败：{exc}")
                continue
            for cand in candidates:
                if not cand.title:
                    continue
                confidence, scores, pairs, mismatches = score_candidate(ref, cand)
                if best is None or confidence > best[1]:
                    best = (cand, confidence, scores, pairs, mismatches)
            if best and best[2].title >= EARLY_EXIT_TITLE_SCORE:
                break
        if best is None:
            return (None, 0.0, None, [], [], errors)
        cand, confidence, scores, pairs, mismatches = best
        return (cand, confidence, scores, pairs, mismatches, errors)

    def _to_result(
        self, index: int, ref: ParsedReference, best: tuple
    ) -> CheckResult:
        cand, confidence, scores, pairs, mismatches, errors = best
        result = CheckResult(index=index, raw=ref.raw, parsed=ref)
        if cand is None:
            if errors:
                # 请求/限流/熔断导致的失败绝不伪装成未找到
                result.status = "error"
                result.error = "；".join(errors)
                result.mismatches = errors
            else:
                result.mismatches = ["所有启用的数据库均未返回候选记录"]
            return result
        status = verdict(ref, cand, scores)
        result.status = status
        result.confidence = confidence
        result.scores = scores
        result.author_pairs = pairs
        result.source = cand.source
        result.doi = cand.doi
        result.found_title = cand.title
        result.found_authors = cand.authors
        result.found_year = cand.year
        result.found_journal = cand.journal
        result.url = cand.url
        result.mismatches = mismatches + errors
        result.retracted = cand.retracted
        result.corrected_reference = build_corrected(ref, cand, status)
        return result

    def check_one(
        self, index: int, ref: ParsedReference, rescue: bool = False
    ) -> CheckResult:
        if not rescue:
            self._log(
                f"#{index + 1} 解析 → 题名={ref.title!r} 作者={ref.authors} "
                f"刊名={ref.journal!r} 年份={ref.year} DOI={ref.doi or '-'}"
            )
        if not ref.title and not ref.doi:
            return CheckResult(
                index=index,
                raw=ref.raw,
                parsed=ref,
                status="error",
                error="无法从这条参考文献中解析出题名",
            )
        if self.cache and not rescue:
            cached = self.cache.get(ref, index)
            if cached:
                return cached

        if rescue:
            # 救援轮：全部数据源串行重查，不受熔断影响（已冷却）
            all_ids = list(self.options.databases) + [
                p
                for p in self.options.second_round_databases
                if p not in self.options.databases
            ]
            best = self._query_providers(ref, all_ids)
            result = self._to_result(index, ref, best)
        else:
            best = self._query_providers(ref, list(self.options.databases))
            result = self._to_result(index, ref, best)
            if result.status in ("partial", "not_found", "error") and not self._cancel.is_set():
                extra_ids = [
                    p
                    for p in self.options.second_round_databases
                    if p not in self.options.databases
                ]
                if extra_ids:
                    best2 = self._query_providers(ref, extra_ids)
                    if best2[0] is not None and best2[1] > result.confidence:
                        result = self._to_result(index, ref, best2)

        if self.cache:
            self.cache.put(ref, result)
        return result

    # ------------------------------------------------------------ 批量核查

    def run_batch(
        self,
        refs: list[ParsedReference],
        on_progress: Callable[[ProgressEvent], None] | None = None,
    ) -> list[CheckResult]:
        self._cancel.clear()
        total = len(refs)
        results: list[CheckResult | None] = [None] * total
        done = 0
        started = time.monotonic()
        self._log(
            f"开始核查 {total} 条，并发 {self.options.concurrency}，"
            f"第一轮 {[PROVIDER_LABELS.get(p, p) for p in self.options.databases]}"
        )

        def emit(log_line: str = "") -> None:
            if on_progress is None:
                return
            elapsed = time.monotonic() - started
            eta = elapsed / done * (total - done) if done else None
            on_progress(
                ProgressEvent(
                    done=done,
                    total=total,
                    eta_seconds=round(eta, 1) if eta is not None else None,
                    circuit_broken=self.breaker.broken_providers,
                    log=log_line,
                )
            )

        workers = max(1, min(self.options.concurrency, total or 1))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(self.check_one, i, ref): i
                for i, ref in enumerate(refs)
            }
            for fut in as_completed(futures):
                i = futures[fut]
                try:
                    results[i] = fut.result()
                except Exception as exc:
                    results[i] = CheckResult(
                        index=i,
                        raw=refs[i].raw,
                        parsed=refs[i],
                        status="error",
                        error=str(exc),
                    )
                done += 1
                r = results[i]
                emit(
                    f"第 {i + 1} 条 {r.status}"
                    + (f"（{r.source}）" if r.source else "")
                )

        # 救援轮：not_found 且零候选（疑似限流/熔断假阴性）串行重查
        rescue_idx = [
            r.index
            for r in results
            if r is not None
            and r.status in ("not_found", "error")
            and not r.found_title
        ]
        if rescue_idx and not self._cancel.is_set():
            self._log(
                f"救援补查：{len(rescue_idx)} 条未拿到候选，串行逐条重查全部数据源"
            )
            for i in rescue_idx:
                if self._cancel.is_set():
                    break
                rescued = self.check_one(i, refs[i], rescue=True)
                if rescued.status not in ("not_found", "error") or rescued.found_title:
                    results[i] = rescued
                    self._log(f"第 {i + 1} 条救援成功 → {rescued.status}")
                emit(f"救援补查第 {i + 1} 条 → {results[i].status}")

        final = [r for r in results if r is not None]
        final.sort(key=lambda r: r.index)
        mark_duplicates(final)
        counts: dict[str, int] = {}
        for r in final:
            counts[r.status] = counts.get(r.status, 0) + 1
        self._log(
            f"核查完成：已验证 {counts.get('verified', 0)}，"
            f"部分匹配 {counts.get('partial', 0)}，"
            f"未找到 {counts.get('not_found', 0)}，异常 {counts.get('error', 0)}，"
            f"耗时 {time.monotonic() - started:.1f} 秒"
        )
        return final
