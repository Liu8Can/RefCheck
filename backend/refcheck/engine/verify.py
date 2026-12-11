"""两轮漏斗式批量核查引擎。

第一轮：并发（默认 8）依次查 Crossref / OpenAlex / Europe PMC，
        题名分 >= 0.98 提前收工，不再查后面的库。
第二轮：仅对 partial / not_found 条目补查 Semantic Scholar / PubMed，
        不整批重跑；补查结果更好才替换。
全程支持随时停止、进度回调（含熔断源列表）、SQLite 缓存命中秒出。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable

from ..clients.base import CircuitBreaker, HttpClient, ProviderError
from ..clients.providers import PROVIDERS, Provider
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
    ) -> None:
        self.options = options or VerifyOptions()
        self.cache = cache
        self.providers = providers or PROVIDERS
        self.http = http or HttpClient(timeout=self.options.timeout_seconds)
        self.breaker = CircuitBreaker(self.options.circuit_breaker_threshold)
        self._cancel = threading.Event()

    def stop(self) -> None:
        self._cancel.set()

    # ------------------------------------------------------------ 单条核查

    def _query_providers(
        self, ref: ParsedReference, provider_ids: list[str]
    ) -> tuple[Candidate | None, float, object, list, list[str]]:
        """依次查给定数据源，返回最佳候选及其评分信息。"""
        best: tuple | None = None
        for pid in provider_ids:
            if self._cancel.is_set() or self.breaker.is_broken(pid):
                continue
            provider = self.providers.get(pid)
            if provider is None:
                continue
            try:
                candidates = provider(ref, self.http)
                self.breaker.record_success(pid)
            except ProviderError:
                self.breaker.record_failure(pid)
                continue
            for cand in candidates:
                if not cand.title:
                    continue
                confidence, scores, pairs, mismatches = score_candidate(ref, cand)
                if best is None or confidence > best[1]:
                    best = (cand, confidence, scores, pairs, mismatches)
            if best and best[2].title >= EARLY_EXIT_TITLE_SCORE:
                break  # 题名近乎完全一致，提前终止该条检索
        return best if best else (None, 0.0, None, [], [])

    def _to_result(
        self, index: int, ref: ParsedReference, best: tuple
    ) -> CheckResult:
        cand, confidence, scores, pairs, mismatches = best
        result = CheckResult(index=index, raw=ref.raw, parsed=ref)
        if cand is None:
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
        result.mismatches = mismatches
        result.retracted = cand.retracted
        result.corrected_reference = build_corrected(ref, cand, status)
        return result

    def check_one(self, index: int, ref: ParsedReference) -> CheckResult:
        if not ref.title and not ref.doi:
            return CheckResult(
                index=index,
                raw=ref.raw,
                parsed=ref,
                status="error",
                error="无法从这条参考文献中解析出题名",
            )
        if self.cache:
            cached = self.cache.get(ref, index)
            if cached:
                return cached

        best = self._query_providers(ref, list(self.options.databases))
        result = self._to_result(index, ref, best)

        # 第二轮补查：仅 partial / not_found，且补查更好才替换
        if result.status in ("partial", "not_found") and not self._cancel.is_set():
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

        def emit() -> None:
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
                except Exception as exc:  # 单条异常不拖垮整批
                    results[i] = CheckResult(
                        index=i,
                        raw=refs[i].raw,
                        parsed=refs[i],
                        status="error",
                        error=str(exc),
                    )
                done += 1
                emit()

        final = [r for r in results if r is not None]
        final.sort(key=lambda r: r.index)
        mark_duplicates(final)
        return final
