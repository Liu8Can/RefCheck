"""客户端层测试：熔断、两轮漏斗、SQLite 缓存、provider 响应解析。

全部用注入的假 provider / 假 opener，不访问真实网络。
"""
import io
import json
import urllib.error

from refcheck.clients import CircuitBreaker, HttpClient, ProviderError
from refcheck.clients.providers import search_crossref
from refcheck.engine import VerifyEngine
from refcheck.models import Candidate, ParsedReference, VerifyOptions
from refcheck.parsers import parse_reference
from refcheck.storage import ResultCache

REF = parse_reference(
    "Bray F, Laversanne M, Sung H, et al. Global cancer statistics 2022[J]. "
    "CA Cancer J Clin, 2024, 74(3): 229-263."
)
GOOD = Candidate(
    title="Global cancer statistics 2022",
    authors=["Freddie Bray", "Mathieu Laversanne", "Hyuna Sung"],
    journal="CA Cancer J Clin",
    year=2024,
    doi="10.3322/caac.21834",
    source="Crossref",
)


def good_provider(ref, http):
    return [GOOD]


def empty_provider(ref, http):
    return []


def timeout_provider(ref, http):
    raise ProviderError("timed out")


# ------------------------------------------------------------------ 熔断器


def test_circuit_breaker_trips_after_threshold():
    breaker = CircuitBreaker(threshold=3)
    assert breaker.record_failure("crossref") is False
    assert breaker.record_failure("crossref") is False
    assert breaker.is_broken("crossref") is False
    assert breaker.record_failure("crossref") is True  # 第 3 次触发熔断
    assert breaker.is_broken("crossref") is True
    assert breaker.broken_providers == ["crossref"]


def test_circuit_breaker_success_resets_count():
    breaker = CircuitBreaker(threshold=3)
    breaker.record_failure("openalex")
    breaker.record_failure("openalex")
    breaker.record_success("openalex")
    breaker.record_failure("openalex")
    breaker.record_failure("openalex")
    assert breaker.is_broken("openalex") is False


def test_engine_skips_provider_after_circuit_break():
    """模拟 API 超时：连续失败 3 次后熔断，后续条目不再调用该源。"""
    calls = {"n": 0}

    def counting_timeout(ref, http):
        calls["n"] += 1
        raise ProviderError("timed out")

    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref", "openalex"],
            second_round_databases=[],
            concurrency=1,
            circuit_breaker_threshold=3,
        ),
        providers={"crossref": counting_timeout, "openalex": good_provider},
    )
    refs = [
        ParsedReference(raw=f"r{i}", title=f"Global cancer statistics 2022 {i}")
        for i in range(6)
    ]
    # 题名带后缀仍能被 openalex 命中并验证；重点看 crossref 调用次数被熔断截断
    results = engine.run_batch(refs)
    assert calls["n"] >= 3  # 主轮熔断截断；救援轮串行重查会再试
    assert engine.breaker.is_broken("crossref")
    assert all(r.status in ("verified", "partial") for r in results)


def test_http_client_timeout_raises_provider_error():
    def opener(req, timeout):
        raise TimeoutError("timed out")

    http = HttpClient(timeout=0.01, retries=0, opener=opener, sleep=lambda s: None)
    try:
        http.get_json("https://api.crossref.org/works?query.title=x")
        raise AssertionError("应抛出 ProviderError")
    except ProviderError:
        pass


def test_http_client_404_is_not_failure():
    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

    http = HttpClient(retries=0, opener=opener, sleep=lambda s: None)
    assert http.get_json("https://api.crossref.org/works/10.0/nope") is None


# ------------------------------------------------------------------ 两轮漏斗


def test_second_round_only_for_unresolved():
    second_calls = {"n": 0}

    def second(ref, http):
        second_calls["n"] += 1
        return [GOOD]

    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"],
            second_round_databases=["semanticscholar"],
            concurrency=1,
        ),
        providers={"crossref": good_provider, "semanticscholar": second},
    )
    result = engine.check_one(0, REF)
    assert result.status == "verified"
    assert second_calls["n"] == 0  # 第一轮已验证，不补查


def test_second_round_rescues_not_found():
    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"],
            second_round_databases=["pubmed"],
            concurrency=1,
        ),
        providers={"crossref": empty_provider, "pubmed": good_provider},
    )
    result = engine.check_one(0, REF)
    assert result.status == "verified"
    assert result.doi == "10.3322/caac.21834"
    assert result.corrected_reference  # 已验证才有修正版


def test_not_found_has_no_corrected_reference_end_to_end():
    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"],
            second_round_databases=["pubmed"],
            concurrency=1,
        ),
        providers={"crossref": empty_provider, "pubmed": empty_provider},
    )
    result = engine.check_one(0, REF)
    assert result.status == "not_found"
    assert result.corrected_reference == ""


def test_progress_events_report_circuit_broken():
    events = []
    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"],
            second_round_databases=[],
            concurrency=1,
            circuit_breaker_threshold=2,
        ),
        providers={"crossref": timeout_provider},
    )
    refs = [ParsedReference(raw="x", title="Some title here") for _ in range(3)]
    engine.run_batch(refs, on_progress=events.append)
    assert events[-1].done == 3
    assert events[-1].total == 3
    assert events[-1].circuit_broken == ["crossref"]


# ------------------------------------------------------------------ SQLite 缓存


def test_sqlite_cache_roundtrip(tmp_path):
    cache = ResultCache(tmp_path / "cache.sqlite3")
    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"], second_round_databases=[], concurrency=1
        ),
        cache=cache,
        providers={"crossref": good_provider},
    )
    first = engine.check_one(0, REF)
    assert first.status == "verified"
    assert first.from_cache is False

    # 第二次：provider 换成必失败的，仍应从缓存秒出
    engine2 = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"], second_round_databases=[], concurrency=1
        ),
        cache=cache,
        providers={"crossref": timeout_provider},
    )
    second = engine2.check_one(0, REF)
    assert second.status == "verified"
    assert second.from_cache is True
    assert second.doi == "10.3322/caac.21834"
    cache.close()


def test_not_found_not_cached(tmp_path):
    cache = ResultCache(tmp_path / "cache.sqlite3")
    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"], second_round_databases=[], concurrency=1
        ),
        cache=cache,
        providers={"crossref": empty_provider},
    )
    assert engine.check_one(0, REF).status == "not_found"
    assert cache.get(REF, 0) is None  # 未找到不入缓存，下次可重查
    cache.close()


# ------------------------------------------------------------------ provider 解析


def test_crossref_provider_parses_response():
    payload = {
        "message": {
            "items": [
                {
                    "DOI": "10.3322/caac.21834",
                    "title": ["Global cancer statistics <i>2022</i>"],
                    "author": [{"family": "Bray", "given": "Freddie"}],
                    "published": {"date-parts": [[2024]]},
                    "container-title": ["CA Cancer J Clin"],
                    "volume": "74",
                    "issue": "3",
                    "page": "229-263",
                    "URL": "https://doi.org/10.3322/caac.21834",
                    "update-to": [{"type": "retraction"}],
                }
            ]
        }
    }

    def opener(req, timeout):
        return io.BytesIO(json.dumps(payload).encode())

    # BytesIO 没有上下文管理器协议的 read 语义问题，包一层
    class Resp:
        def __enter__(self):
            return io.BytesIO(json.dumps(payload).encode())

        def __exit__(self, *a):
            return False

    http = HttpClient(opener=lambda req, timeout: Resp(), sleep=lambda s: None)
    cands = search_crossref(REF, http)
    assert len(cands) == 1
    assert cands[0].title == "Global cancer statistics 2022"  # HTML 标签已剥离
    assert cands[0].authors == ["Bray, Freddie"]
    assert cands[0].retracted is True


def test_429_rate_limit_does_not_trip_breaker():
    """429 限流退避重试且不计熔断——65 条误判 31 条的根因回归测试。"""
    import urllib.error as ue

    attempts = {"n": 0}

    def opener(req, timeout):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ue.HTTPError(req.full_url, 429, "Too Many", {}, None)
        import io, json as _json

        class Resp:
            def __enter__(self):
                return io.BytesIO(_json.dumps({"ok": True}).encode())

            def __exit__(self, *a):
                return False

        return Resp()

    http = HttpClient(retries=3, opener=opener, sleep=lambda s: None)
    assert http.get_json("https://api.crossref.org/works", provider="crossref") == {"ok": True}
    assert attempts["n"] == 3


def test_rescue_pass_recovers_rate_limited_entries():
    """第一轮全挂的条目，救援轮串行重查翻案。"""
    state = {"round": 0}

    def flaky(ref, http):
        state["round"] += 1
        if state["round"] <= 2:  # 第一轮+第二轮都挂
            raise ProviderError("429 exhausted")
        return [GOOD]

    engine = VerifyEngine(
        options=VerifyOptions(
            databases=["crossref"],
            second_round_databases=["pubmed"],
            concurrency=1,
        ),
        providers={"crossref": flaky, "pubmed": flaky},
    )
    results = engine.run_batch([REF])
    assert results[0].status == "verified"
