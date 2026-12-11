"""逐字段量化评分与三档判定引擎。

判定阈值（防幻觉红线）：
- 已验证 verified：题名分 >= 0.93 且作者/年份无硬性冲突
- 部分匹配 partial：题名分 0.80 ~ 0.93，或题名达标但作者/年份硬冲突
- 未找到 not_found：题名分 < 0.80 —— 严禁生成修正版
"""
from __future__ import annotations

import difflib
import re
import unicodedata

from ..parsers.reference import clean_title
from ..models import (
    AuthorPair,
    Candidate,
    CheckResult,
    FieldScores,
    ParsedReference,
    Status,
)

VERIFIED_TITLE_THRESHOLD = 0.93
PARTIAL_TITLE_THRESHOLD = 0.80

# 常见期刊缩写 → 全称（刊名分计算前先归一）
JOURNAL_ABBREVIATIONS: dict[str, str] = {
    "n engl j med": "new england journal of medicine",
    "nejm": "new england journal of medicine",
    "lancet oncol": "lancet oncology",
    "jama oncol": "jama oncology",
    "nat commun": "nature communications",
    "nat med": "nature medicine",
    "nat rev cancer": "nature reviews cancer",
    "cancer cell": "cancer cell",
    "signal transduct target ther": "signal transduction and targeted therapy",
    "mol cancer": "molecular cancer",
    "proc natl acad sci usa": "proceedings of the national academy of sciences",
    "pnas": "proceedings of the national academy of sciences",
    "br j cancer": "british journal of cancer",
    "eur j cancer": "european journal of cancer",
    "ann oncol": "annals of oncology",
    "j clin oncol": "journal of clinical oncology",
    "clin cancer res": "clinical cancer research",
    "int j cancer": "international journal of cancer",
    "am j med": "american journal of medicine",
    "bmj": "bmj",
    "jama": "jama",
}


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", clean_title(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similarity(a: str, b: str) -> float:
    """编辑距离（SequenceMatcher）+ 词集合 Jaccard 的加权相似度。"""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jaccard = len(ta & tb) / len(ta | tb) if ta and tb else 0.0
    score = 0.55 * ratio + 0.45 * jaccard
    if na in nb or nb in na:
        score = max(score, 0.95)
    # 题名被截断引用（词集合近乎子集）是强证据，如只引主标题不引副标题
    smaller, larger = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(smaller) >= 4:
        containment = len(smaller & larger) / len(smaller)
        if containment >= 0.9:
            score = max(
                score, 0.85 + 0.10 * containment * (len(smaller) / len(larger)) ** 0.5
            )
    return round(score, 4)


def _expand_journal(name: str) -> str:
    return JOURNAL_ABBREVIATIONS.get(normalize(name), name)


def journal_similarity(a: str, b: str) -> float:
    """刊名相似度，兼容缩写刊名与全称（映射表 + 词级子序列匹配）。"""
    a, b = _expand_journal(a), _expand_journal(b)
    sim = similarity(a, b)
    if sim >= 0.85:
        return sim
    ta, tb = normalize(a).split(), normalize(b).split()
    if not ta or not tb:
        return sim
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)

    def is_subseq(x: str, y: str) -> bool:
        it = iter(y)
        return all(c in it for c in x)

    def token_match(x: str, y: str) -> bool:
        return (
            x == y
            or y.startswith(x)
            or x.startswith(y)
            or (len(x) == 1 and y.startswith(x))
            or (len(x) >= 3 and is_subseq(x, y))
        )

    meaningful = [x for x in short if len(x) > 1]
    if meaningful and all(any(token_match(x, y) for y in long_) for x in meaningful):
        return max(sim, 0.9)
    return sim


def author_surname(author: str) -> str:
    """从各种作者写法里提取姓；团体作者返回空（不参与比对、不扣分）。"""
    first = re.sub(r"\bet al\.?$", "", (author or "").strip(), flags=re.I).strip()
    if not first:
        return ""
    if re.search(r"[\u4e00-\u9fff]", first):
        return re.sub(r"\s+", "", first)
    if re.search(
        r"\b(group|consortium|committee|collaborators|investigators)\b",
        first,
        flags=re.I,
    ):
        return ""
    if "," in first:  # "Bray, Freddie"
        return first.split(",")[0].strip()
    parts = first.split()
    if len(parts) == 1:
        return parts[0]

    def is_initials(w: str) -> bool:
        w = w.strip(".")
        return bool(re.fullmatch(r"([A-Z]\.?){1,3}", w)) or len(w) == 1

    name_parts = [w for w in parts if not is_initials(w)]
    if len(name_parts) == 1:  # "Bray F" / "F Bray" / "Jiang YZ"
        return name_parts[0]
    if not name_parts:
        return parts[0]
    return name_parts[-1]  # 全名形式 "Freddie Bray"：姓在最后


def author_field_score(
    ref: ParsedReference, cand: Candidate
) -> tuple[float, list[AuthorPair]]:
    """作者逐个配对分。原文带 et al 时只核列出的作者。"""
    if not ref.authors or not cand.authors:
        return 0.0, []
    cand_surnames = [author_surname(a) for a in cand.authors]
    pairs: list[AuthorPair] = []
    matched = 0
    for a in ref.authors:
        surname = author_surname(a)
        if not surname:
            matched += 1
            pairs.append(AuthorPair(a, "", "团体作者，不比对"))
            continue
        hit = ""
        for full, cs in zip(cand.authors, cand_surnames):
            if cs and normalize(surname) == normalize(cs):
                hit = full
                break
        if hit:
            matched += 1
        pairs.append(AuthorPair(a, hit))
    score = matched / len(ref.authors) if ref.authors else 0.0
    return round(score, 4), pairs


def year_field_score(ref: ParsedReference, cand: Candidate) -> float:
    if not ref.year or not cand.year:
        return 0.0
    if ref.year == cand.year:
        return 1.0
    if abs(ref.year - cand.year) == 1:
        return 0.7
    return 0.0


def score_candidate(
    ref: ParsedReference, cand: Candidate
) -> tuple[float, FieldScores, list[AuthorPair], list[str]]:
    """返回 (综合置信度, 逐字段分, 作者配对, 大白话差异说明)。"""
    title_sim = similarity(ref.title, cand.title)
    author_score, pairs = author_field_score(ref, cand)
    venue_score = (
        journal_similarity(ref.journal, cand.journal)
        if ref.journal and cand.journal
        else 0.0
    )
    y_score = year_field_score(ref, cand)
    scores = FieldScores(
        title=title_sim, author=author_score, venue=venue_score, year=y_score
    )

    mismatches: list[str] = []
    confidence = title_sim * 0.75
    if ref.year and cand.year:
        if ref.year == cand.year:
            confidence += 0.10
        elif abs(ref.year - cand.year) == 1:
            confidence += 0.07
            mismatches.append(
                f"年份相差 1 年：原文 {ref.year} / 库中 {cand.year}"
                "（可能为在线优先出版与正式刊期之差）"
            )
        else:
            mismatches.append(f"年份不一致：原文 {ref.year} / 库中 {cand.year}")
    elif cand.year:
        confidence += 0.05

    surname = author_surname(ref.authors[0]) if ref.authors else ""
    if surname and cand.authors:
        if any(
            normalize(surname) == normalize(author_surname(a)) for a in cand.authors
        ):
            confidence += 0.10
        else:
            mismatches.append(
                f"首作者不一致：原文 {surname} / 库中 {', '.join(cand.authors[:3])}"
            )
    elif cand.authors:
        confidence += 0.05

    if ref.journal and cand.journal:
        confidence += 0.05 * venue_score
        if venue_score < 0.5:
            mismatches.append(f"刊名不一致：原文 {ref.journal} / 库中 {cand.journal}")
    elif cand.journal:
        confidence += 0.025

    if ref.doi and cand.doi and ref.doi.lower() == cand.doi.lower():
        confidence = max(confidence, 0.99)
    if cand.retracted:
        mismatches.append("警告：该文献在 Crossref 中有撤稿（retraction）标记")

    return round(min(confidence, 1.0), 4), scores, pairs, mismatches


def verdict(
    ref: ParsedReference, cand: Candidate, scores: FieldScores
) -> Status:
    """三档判定。题名达标但作者/年份硬冲突时降为部分匹配。"""
    if scores.title < PARTIAL_TITLE_THRESHOLD:
        return "not_found"
    if scores.title < VERIFIED_TITLE_THRESHOLD:
        return "partial"
    surname = author_surname(ref.authors[0]) if ref.authors else ""
    author_conflict = bool(
        surname
        and cand.authors
        and not any(
            normalize(surname) == normalize(author_surname(a)) for a in cand.authors
        )
    )
    year_conflict = bool(
        ref.year and cand.year and abs(ref.year - cand.year) > 1
    )
    if author_conflict or year_conflict:
        return "partial"
    return "verified"


def format_authors_gbt(authors: list[str]) -> str:
    names: list[str] = []
    for a in authors:
        a = (a or "").strip()
        if not a:
            continue
        if re.search(r"[\u4e00-\u9fff]", a):
            names.append(re.sub(r"\s+", "", a))
        elif "," in a:  # "Bray, Freddie" -> "Bray F"
            surname, given = [x.strip() for x in a.split(",", 1)]
            initials = "".join(
                w[0].upper() for w in re.split(r"[\s\-]+", given) if w
            )
            names.append(f"{surname} {initials}" if initials else surname)
        else:
            parts = a.split()
            if len(parts) == 1:
                names.append(parts[0])
            elif re.fullmatch(r"([A-Z]\.?){1,3}", parts[-1].strip(".")) and len(parts[-1]) <= 3:
                # PubMed 形式 "Bray F"：姓在前、缩写在后，原样保留
                names.append(f"{parts[0]} {parts[-1].strip('.')}")
            else:
                initials = "".join(p[0].upper() for p in parts[:-1] if p)
                names.append(f"{parts[-1]} {initials}")
    if len(names) > 3:
        return ", ".join(names[:3]) + ", et al"
    return ", ".join(names)


def build_corrected(
    ref: ParsedReference, cand: Candidate, status: Status
) -> str:
    """生成 GB/T 7714 修正版。not_found 时恒返回空字符串（红线）。"""
    if status == "not_found":
        return ""
    authors = format_authors_gbt(cand.authors) or ", ".join(ref.authors)
    doc_type = ref.doc_type or "J"
    out = f"{authors}. {clean_title(cand.title)}[{doc_type}]."
    journal = cand.journal or ref.journal
    year = cand.year or ref.year
    volume = cand.volume or ref.volume
    issue = cand.issue or ref.issue
    pages = cand.pages or ref.pages
    tail = journal
    if year:
        tail += f", {year}"
    if volume:
        tail += f", {volume}"
        if issue:
            tail += f"({issue})"
    if pages:
        tail += f": {pages}"
    if tail:
        out += f" {tail}."
    if cand.doi:
        out += f" DOI:{cand.doi}."
    return out


def mark_duplicates(results: list[CheckResult]) -> None:
    """同 DOI 或同规范化题名标为重复，指向首次出现的条目序号。"""
    seen_doi: dict[str, int] = {}
    seen_title: dict[str, int] = {}
    for r in results:
        doi_key = r.doi.lower() if r.doi else ""
        title_key = normalize(r.found_title or r.parsed.title)
        if doi_key and doi_key in seen_doi:
            r.duplicate_of = seen_doi[doi_key]
        elif title_key and title_key in seen_title:
            r.duplicate_of = seen_title[title_key]
        if doi_key:
            seen_doi.setdefault(doi_key, r.index)
        if title_key:
            seen_title.setdefault(title_key, r.index)
