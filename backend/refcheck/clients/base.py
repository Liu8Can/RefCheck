"""HTTP 基础层与熔断器。

韧性规则：
- 单请求超时由 VerifyOptions.timeout_seconds 控制，429/5xx 退避重试 1 次
- 某数据源连续失败达到阈值（默认 3）后熔断，本批剩余条目跳过该源，
  避免一个连不上的库拖慢整批；熔断源经 ProgressEvent 通知前端弹 Toast
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from typing import Callable

USER_AGENT = "RefCheck/3.0 (local desktop tool; no telemetry)"


class ProviderError(RuntimeError):
    """数据源请求失败（超时、限流、5xx 等），计入熔断统计。"""


class HttpClient:
    """可注入 opener 以便测试模拟超时/限流，无需真实网络。"""

    def __init__(
        self,
        timeout: float = 15.0,
        retries: int = 1,
        opener: Callable | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.timeout = timeout
        self.retries = retries
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep

    def get_json(self, url: str):
        last_err: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                )
                with self._opener(req, timeout=self.timeout) as resp:
                    return json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (400, 404):
                    return None  # 查无此条目是正常结果，不计失败
                self._sleep(1.5 * (attempt + 1) if e.code == 429 else 1.0 * (attempt + 1))
            except Exception as e:  # 超时、连接重置、DNS 等
                last_err = e
                self._sleep(1.0 * (attempt + 1))
        raise ProviderError(str(last_err))


class CircuitBreaker:
    """按数据源统计连续失败；成功清零，达阈值熔断（本批内不再调用）。"""

    def __init__(self, threshold: int = 3) -> None:
        self.threshold = threshold
        self._failures: dict[str, int] = {}
        self._broken: set[str] = set()
        self._lock = threading.Lock()

    def is_broken(self, provider: str) -> bool:
        with self._lock:
            return provider in self._broken

    def record_success(self, provider: str) -> None:
        with self._lock:
            self._failures[provider] = 0

    def record_failure(self, provider: str) -> bool:
        """记录一次失败；返回 True 表示本次失败触发了熔断。"""
        with self._lock:
            self._failures[provider] = self._failures.get(provider, 0) + 1
            if (
                self._failures[provider] >= self.threshold
                and provider not in self._broken
            ):
                self._broken.add(provider)
                return True
            return False

    @property
    def broken_providers(self) -> list[str]:
        with self._lock:
            return sorted(self._broken)
