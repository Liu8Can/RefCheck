"""前后端共享的数据模型（与 frontend/src/types/api.ts 一一对应）。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

Status = Literal["verified", "partial", "not_found", "error"]
DatabaseId = Literal["crossref", "openalex", "europepmc", "semanticscholar", "pubmed"]


@dataclass
class ParsedReference:
    """一条参考文献解析后的标准字段。"""

    raw: str
    authors: list[str] = field(default_factory=list)
    title: str = ""
    journal: str = ""
    year: int | None = None
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    doc_type: str = ""

    @property
    def volume_issue_pages(self) -> str:
        out = self.volume
        if self.issue:
            out += f"({self.issue})"
        if self.pages:
            out += f": {self.pages}" if out else self.pages
        return out

    def to_dict(self) -> dict:
        data = asdict(self)
        data["volume_issue_pages"] = self.volume_issue_pages
        return data


@dataclass
class Candidate:
    """某个学术数据库返回的一条候选记录。"""

    title: str
    authors: list[str] = field(default_factory=list)
    journal: str = ""
    year: int | None = None
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    url: str = ""
    source: str = ""
    retracted: bool = False


@dataclass
class AuthorPair:
    input_author: str
    matched_author: str = ""  # 空字符串表示未匹配
    note: str = ""


@dataclass
class FieldScores:
    title: float = 0.0
    author: float = 0.0
    venue: float = 0.0
    year: float = 0.0


@dataclass
class CheckResult:
    index: int
    raw: str
    parsed: ParsedReference
    status: Status = "not_found"
    confidence: float = 0.0
    scores: FieldScores = field(default_factory=FieldScores)
    author_pairs: list[AuthorPair] = field(default_factory=list)
    source: str = ""
    doi: str = ""
    found_title: str = ""
    found_authors: list[str] = field(default_factory=list)
    found_year: int | None = None
    found_journal: str = ""
    url: str = ""
    mismatches: list[str] = field(default_factory=list)
    retracted: bool = False
    duplicate_of: int | None = None
    corrected_reference: str = ""  # not_found 时恒为空（防二次幻觉红线）
    error: str = ""
    from_cache: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class VerifyOptions:
    databases: list[DatabaseId] = field(
        default_factory=lambda: ["crossref", "openalex", "europepmc"]
    )
    second_round_databases: list[DatabaseId] = field(
        default_factory=lambda: ["semanticscholar", "pubmed"]
    )
    concurrency: int = 8
    timeout_seconds: float = 15.0
    circuit_breaker_threshold: int = 5


@dataclass
class ProgressEvent:
    done: int
    total: int
    eta_seconds: float | None = None
    circuit_broken: list[str] = field(default_factory=list)  # 已熔断跳过的数据源
    log: str = ""  # 本次事件附带的日志行（前端日志面板实时追加）
