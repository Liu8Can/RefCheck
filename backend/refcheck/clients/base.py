"""HTTP 基础层、限流器与熔断器。

韧性规则（v3.0.1 修订，源于 65 条实测 31 条误判未找到）：
- 429 是限流不是故障：尊重 Retry-After，指数退避重试最多 3 次，
  且不计入熔断统计——旧版把 429 当失败，连挂 3 次整批跳过，
  后续条目全部变 0 分，这是误判的直接原因。
- 每数据源有最小请求间隔限流器，并发再高也不会瞬时打爆接口。
- 熔断只统计真故障（超时/连接失败/5xx），阈值 5，30 秒后半开恢复。
- Crossref / OpenAlex 带 mailto 进入 polite pool，限流额度更高。
"""
from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.request
from typing import Callable

CONTACT_MAILTO = "refcheck@users.noreply.github.com"
USER_AGENT = f"RefCheck/3.0 (local desktop tool; mailto:{CONTACT_MAILTO})"


class ProviderError(RuntimeError):
    """数据源真故障（超时、连接失败、5xx），计入熔断统计。"""


class RateLimiter:
    """每数据源最小请求间隔，线程安全。"""

    def __init__(self, min_interval: float) -> None:
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            start = max(now, self._next_at)
            self._next_at = start + self.min_interval
        delay = start - now
        if delay > 0:
            time.sleep(delay)


# 各数据源礼貌间隔（秒）：Crossref polite pool 约 50 req/s，
# OpenAlex 约 10 req/s，Semantic Scholar 无 key 约 1 req/s，PubMed 3 req/s
PROVIDER_INTERVALS = {
    "crossref": 0.12,
    "openalex": 0.2,
    "europepmc": 0.12,
    "semanticscholar": 0.35,
    "pubmed": 0.35,
}


class HttpClient:
    """可注入 opener 以便测试模拟超时/限流，无需真实网络。"""

    def __init__(
        self,
        timeout: float = 15.0,
        retries: int = 3,
        opener: Callable | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep
        self.on_log = on_log
        self._limiters = {
            pid: RateLimiter(interval)
            for pid, interval in PROVIDER_INTERVALS.items()
        }

    def _log(self, message: str) -> None:
        if self.on_log:
            self.on_log(message)

    def get_json(self, url: str, provider: str = ""):
        limiter = self._limiters.get(provider)
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            if limiter:
                limiter.wait()
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                )
                with self._opener(req, timeout=self.timeout) as resp:
                    status = getattr(resp, "status", 200)
                    self._log(f"GET {url[:160]} → {status}")
                    return json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                last_err = e
                self._log(f"GET {url[:160]} → HTTP {e.code}")
                if e.code in (400, 404):
                    return None  # 查无此条目是正常结果，不计失败
                if e.code == 429:
                    retry_after = e.headers.get("Retry-After") if e.headers else None
                    try:
                        wait = float(retry_after) if retry_after else 2.0 * (2**attempt)
                    except ValueError:
                        wait = 2.0 * (2**attempt)
                    wait = min(wait, 12.0) + random.uniform(0, 0.5)
                    self._log(
                        f"{provider or '数据源'} 限流 429，等待 {wait:.1f} 秒重试"
                        f"（第 {attempt + 1} 次）"
                    )
                    if attempt < self.retries:
                        self._sleep(wait)
                        continue
                    # 限流重试耗尽：返回空候选而非故障，不触发熔断，
                    # 条目会进入串行补查通道
                    self._log(f"{provider or '数据源'} 限流重试耗尽，本条暂跳过该源")
                    return None
                self._sleep(1.0 * (attempt + 1))
            except Exception as e:  # 超时、连接重置、DNS 等真故障
                last_err = e
                self._log(f"GET {url[:160]} → 失败：{e}")
                self._sleep(1.0 * (attempt + 1))
        raise ProviderError(str(last_err))


class CircuitBreaker:
    """按数据源统计连续真故障；达阈值熔断，冷却后半开恢复。"""

    def __init__(self, threshold: int = 5, cooldown: float = 30.0) -> None:
        self.threshold = threshold
        self.cooldown = cooldown
        self._failures: dict[str, int] = {}
        self._broken_at: dict[str, float] = {}
        self._lock = threading.Lock()

    def is_broken(self, provider: str) -> bool:
        with self._lock:
            broken_at = self._broken_at.get(provider)
            if broken_at is None:
                return False
            if time.monotonic() - broken_at >= self.cooldown:
                # 半开：允许再试，失败计数清零重新统计
                del self._broken_at[provider]
                self._failures[provider] = 0
                return False
            return True

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._failures[provider] = 0
            self._broken_at.pop(provider, None)

    def record_failure(self, provider: str) -> bool:
        """记录一次真故障；返回 True 表示本次触发熔断。"""
        with self._lock:
            self._failures[provider] = self._failures.get(provider, 0) + 1
            if (
                self._failures[provider] >= self.threshold
                and provider not in self._broken_at
            ):
                self._broken_at[provider] = time.monotonic()
                return True
            return False

    @property
    def broken_providers(self) -> list[str]:
        with self._lock:
            now = time.monotonic()
            return sorted(
                p
                for p, at in self._broken_at.items()
                if now - at < self.cooldown
            )
