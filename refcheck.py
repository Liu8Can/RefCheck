#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
参考文献核查（本地桌面版）

不依赖 truecite.org 的接口：本地解析 GB/T 7714 / APA 等格式的参考文献，
直连 Crossref、OpenAlex、Europe PMC、Semantic Scholar、PubMed 公开接口逐条核查，
给出状态（已验证 / 部分匹配 / 未找到）、置信度、DOI 与字段差异，
并可导出 CSV、JSON 和按 GB/T 7714 重构的修正版参考文献。

用法：
    图形界面：  python 参考文献核查.py
    命令行：    python 参考文献核查.py --cli refs.txt --out 结果.csv

仅用 Python 标准库，无需安装任何依赖（Python 3.9+）。
"""

import argparse
import csv
import difflib
import hashlib
import json
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from pathlib import Path
from queue import Queue, Empty
from xml.etree import ElementTree

APP_NAME = "引真 RefCheck · 参考文献核查"
VERSION = "2.0.0"
USER_AGENT = f"ReferenceChecker/{VERSION} (local desktop tool)"
CACHE_PATH = Path.home() / ".reference_checker_cache.json"
ALL_DATABASES = ["crossref", "openalex", "europepmc", "semanticscholar", "pubmed"]
DB_LABELS = {
    "crossref": "Crossref",
    "openalex": "OpenAlex",
    "europepmc": "Europe PMC",
    "semanticscholar": "Semantic Scholar",
    "pubmed": "PubMed",
}
DEFAULT_DATABASES = ["crossref", "openalex", "europepmc"]


# ---------------------------------------------------------------- 解析参考文献

@dataclass
class ParsedRef:
    raw: str
    authors: str = ""
    title: str = ""
    journal: str = ""
    year: int | None = None
    volume: str = ""
    issue: str = ""
    pages: str = ""
    doi: str = ""
    doc_type: str = ""


DOI_RE = re.compile(r"10\.\d{4,9}/[^\s,;，；\]\)）]+")
YEAR_RE = re.compile(r"(?:19|20)\d{2}")


def parse_reference(raw: str) -> ParsedRef:
    text = re.sub(r"\s+", " ", raw).strip()
    text = re.sub(r"^\[\d+\]\s*", "", text)
    text = re.sub(r"^\d+[\.\)、]\s*", "", text)
    ref = ParsedRef(raw=raw.strip())

    m = DOI_RE.search(text)
    if m:
        ref.doi = m.group(0).rstrip(".。")

    # GB/T 7714：作者. 题名[文献类型]. 刊名, 年, 卷(期): 页码.
    m = re.match(
        r"^(?P<authors>.+?)[\.。]\s*(?P<title>.+?)\[(?P<type>[A-Za-z/]+)\]"
        r"[\.。]?\s*(?P<rest>.*)$",
        text,
    )
    if m:
        ref.authors = m.group("authors").strip()
        ref.title = m.group("title").strip().rstrip(".。")
        ref.doc_type = m.group("type").upper()
        rest = m.group("rest")
        jm = re.match(
            r"^(?P<journal>.+?)[,，]\s*(?P<year>(?:19|20)\d{2})"
            r"(?:[,，]\s*(?P<vol>\d+)(?:\((?P<issue>[^)]+)\))?)?"
            r"(?:\s*[:：]\s*(?P<pages>[0-9A-Za-z\.\-–—]+))?",
            rest,
        )
        if jm:
            ref.journal = jm.group("journal").strip()
            ref.year = int(jm.group("year"))
            ref.volume = jm.group("vol") or ""
            ref.issue = jm.group("issue") or ""
            ref.pages = (jm.group("pages") or "").rstrip(".。")
        return ref

    # APA：作者 (年). 题名. 刊名, 卷(期), 页码.
    m = re.match(
        r"^(?P<authors>.+?)\s*\((?P<year>(?:19|20)\d{2})[a-z]?\)[\.。]\s*"
        r"(?P<title>.+?)[\.。]\s*(?P<rest>.*)$",
        text,
    )
    if m:
        ref.authors = m.group("authors").strip()
        ref.year = int(m.group("year"))
        ref.title = m.group("title").strip()
        rest = m.group("rest")
        jm = re.match(r"^(?P<journal>.+?)[,，]\s*(?P<vol>\d+)", rest)
        if jm:
            ref.journal = jm.group("journal").strip()
            ref.volume = jm.group("vol")
        return ref

    # 兜底：按句号切分，取最长一段当题名，年份取最后一个出现的
    parts = [p.strip() for p in re.split(r"[\.。]\s+", text) if p.strip()]
    if parts:
        ref.title = max(parts, key=len).rstrip(".。")
        ref.authors = parts[0] if parts[0] != ref.title else ""
    years = YEAR_RE.findall(text)
    if years:
        ref.year = int(years[-1])
    return ref


def split_references(text: str) -> list[str]:
    """把粘贴/导入的文本切成一条条参考文献，兼容编号列表与逐行列表。"""
    if re.search(r"@\w+\s*\{", text):
        bib = bibtex_to_refs(text)
        if bib:
            return bib
    if re.search(r"^TY  - ", text, re.M):
        ris = ris_to_refs(text)
        if ris:
            return ris
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in text.split("\n")]
    numbered = [ln for ln in lines if re.match(r"^(\[\d+\]|\d+[\.\)、])\s*", ln)]
    refs: list[str] = []
    if len(numbered) >= 2:
        current = ""
        for ln in lines:
            if not ln:
                continue
            if re.match(r"^(\[\d+\]|\d+[\.\)、])\s*", ln):
                if current:
                    refs.append(current)
                current = ln
            else:  # 续行（换行折断的同一条）
                current = f"{current} {ln}" if current else ln
        if current:
            refs.append(current)
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
        if len(blocks) >= 2 and all(len(b) > 30 for b in blocks):
            refs = [re.sub(r"\s*\n\s*", " ", b) for b in blocks]
        else:
            refs = [ln for ln in lines if len(ln) > 15]
    return refs


def bibtex_to_refs(text: str) -> list:
    refs = []
    for m in re.finditer(r"@\w+\s*\{[^,]+,(.*?)\n\}", text, re.S):
        body = m.group(1)
        fields = {}
        for fm in re.finditer(r"(\w+)\s*=\s*[\{\"](.*?)[\}\"]\s*(?:[,\n]|$)", body, re.S):
            fields[fm.group(1).lower()] = re.sub(r"\s+", " ", fm.group(2)).strip(" {}")
        if not fields.get("title"):
            continue
        authors = fields.get("author", "").replace(" and ", ", ")
        ref = f"{authors}. {fields['title']}[J]."
        journal = fields.get("journal") or fields.get("booktitle", "")
        tail = journal
        if fields.get("year"):
            tail += f", {fields['year']}"
        if fields.get("volume"):
            tail += f", {fields['volume']}"
            if fields.get("number"):
                tail += f"({fields['number']})"
        if fields.get("pages"):
            tail += f": {fields['pages'].replace('--', '-')}"
        if tail.strip(", "):
            ref += f" {tail}."
        if fields.get("doi"):
            ref += f" DOI:{fields['doi']}."
        refs.append(ref)
    return refs


def ris_to_refs(text: str) -> list:
    refs, cur = [], {}
    def flush():
        if cur.get("TI"):
            authors = ", ".join(cur.get("AU", []))
            ref = f"{authors}. {cur['TI']}[J]."
            tail = cur.get("JO", "")
            if cur.get("PY"):
                tail += f", {cur['PY'][:4]}"
            if cur.get("VL"):
                tail += f", {cur['VL']}"
                if cur.get("IS"):
                    tail += f"({cur['IS']})"
            if cur.get("SP"):
                tail += f": {cur['SP']}" + (f"-{cur['EP']}" if cur.get("EP") else "")
            if tail.strip(", "):
                ref += f" {tail}."
            if cur.get("DO"):
                ref += f" DOI:{cur['DO']}."
            refs.append(ref)
    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - (.*)$", line.strip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur = {}
        elif tag == "ER":
            flush()
            cur = {}
        elif tag == "AU":
            cur.setdefault("AU", []).append(val)
        else:
            cur[tag] = val
    flush()
    return refs


def read_docx_text(path: Path) -> str:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml")
    root = ElementTree.fromstring(xml)
    paras = []
    for p in root.iter(f"{{{ns}}}p"):
        t = "".join(node.text or "" for node in p.iter(f"{{{ns}}}t"))
        if t.strip():
            paras.append(t.strip())
    return "\n".join(paras)


# ---------------------------------------------------------------- 相似度

def clean_title(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", s).strip()


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKD", clean_title(s))
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.lower()
    s = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def similarity(a: str, b: str) -> float:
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
    return round(score, 4)


def journal_similarity(a: str, b: str) -> float:
    """刊名相似度，兼容缩写刊名与全称（N Engl J Med ~ New England Journal of Medicine）。"""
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
        return x == y or y.startswith(x) or x.startswith(y) or \
            (len(x) == 1 and y.startswith(x)) or \
            (len(x) >= 3 and is_subseq(x, y))

    meaningful = [x for x in short if len(x) > 1]
    if meaningful and all(
        any(token_match(x, y) for y in long_) for x in meaningful
    ):
        return max(sim, 0.9)
    return sim


def first_author_surname(authors: str) -> str:
    if not authors:
        return ""
    first = re.split(r"[,，;；、]|\band\b|&", authors)[0].strip()
    first = re.sub(r"\bet al\.?$", "", first, flags=re.I).strip()
    if re.search(r"[\u4e00-\u9fff]", first):
        return re.sub(r"\s+", "", first)
    # 团体作者（... Collaborative Group / Consortium 等）不做首作者比对
    if re.search(r"\b(group|consortium|committee|collaborators|investigators)\b",
                 first, flags=re.I):
        return ""
    parts = first.split()
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    def is_initials(w: str) -> bool:
        w = w.strip(".")
        return bool(re.fullmatch(r"([A-Z]\.?){1,3}", w)) or len(w) == 1

    # 带缩写名时姓是那个非缩写的词："Bray F" / "Jiang YZ" / "F Bray" -> 姓
    name_parts = [w for w in parts if not is_initials(w)]
    if len(name_parts) == 1:
        return name_parts[0]
    if not name_parts:
        return parts[0]
    # 全名形式 "Freddie Bray" / "Yi-Zhou Jiang"：姓在最后
    return name_parts[-1]


# ---------------------------------------------------------------- 各数据库接口

def http_get_json(url: str, timeout: int = 15, retries: int = 1):
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429:
                time.sleep(1.5 * (attempt + 1))
                continue
            if e.code in (400, 404):
                return None
            time.sleep(1.0 * (attempt + 1))
        except Exception as e:
            last_err = e
            time.sleep(1.0 * (attempt + 1))
    raise RuntimeError(str(last_err))


@dataclass
class Candidate:
    source: str
    title: str = ""
    authors: list = field(default_factory=list)
    year: int | None = None
    journal: str = ""
    doi: str = ""
    url: str = ""
    volume: str = ""
    issue: str = ""
    pages: str = ""
    retracted: bool = False


def search_crossref(ref: ParsedRef) -> list[Candidate]:
    if ref.doi:
        data = http_get_json(
            "https://api.crossref.org/works/" + urllib.parse.quote(ref.doi, safe="")
        )
        items = [data["message"]] if data and data.get("message") else []
    else:
        params = urllib.parse.urlencode({
            "query.title": ref.title,
            "rows": 5,
            "select": "DOI,title,author,published,issued,container-title,volume,issue,page,URL,update-to",
        })
        data = http_get_json(f"https://api.crossref.org/works?{params}")
        items = (data or {}).get("message", {}).get("items", [])
    out = []
    for it in items:
        year = None
        for key in ("published", "issued"):
            parts = it.get(key, {}).get("date-parts", [[None]])
            if parts and parts[0] and parts[0][0]:
                year = parts[0][0]
                break
        authors = []
        for a in it.get("author", []) or []:
            family, given = a.get("family", ""), a.get("given", "")
            if family and given:
                authors.append(f"{family}, {given}")
            elif family or given:
                authors.append(family or given)
        out.append(Candidate(
            source="Crossref",
            title=clean_title((it.get("title") or [""])[0]),
            authors=authors,
            year=year,
            journal=(it.get("container-title") or [""])[0],
            doi=it.get("DOI", ""),
            url=it.get("URL", ""),
            volume=str(it.get("volume", "") or ""),
            issue=str(it.get("issue", "") or ""),
            pages=str(it.get("page", "") or ""),
            retracted=any(
                str(u.get("type", "")).lower() in ("retraction", "withdrawal")
                for u in it.get("update-to", []) or []
            ),
        ))
    return out


def search_openalex(ref: ParsedRef) -> list[Candidate]:
    if ref.doi:
        url = "https://api.openalex.org/works/doi:" + urllib.parse.quote(ref.doi, safe="")
        data = http_get_json(url)
        items = [data] if data and data.get("id") else []
    else:
        params = urllib.parse.urlencode({
            "search": ref.title,
            "per-page": 5,
            "select": "id,doi,title,authorships,publication_year,primary_location,biblio",
        })
        data = http_get_json(f"https://api.openalex.org/works?{params}")
        items = (data or {}).get("results", [])
    out = []
    for it in items:
        loc = (it.get("primary_location") or {}).get("source") or {}
        biblio = it.get("biblio") or {}
        pages = ""
        if biblio.get("first_page"):
            pages = str(biblio["first_page"])
            if biblio.get("last_page"):
                pages += f"-{biblio['last_page']}"
        doi = (it.get("doi") or "").replace("https://doi.org/", "")
        out.append(Candidate(
            source="OpenAlex",
            title=it.get("title") or "",
            authors=[
                a.get("author", {}).get("display_name", "")
                for a in it.get("authorships", []) or []
            ],
            year=it.get("publication_year"),
            journal=loc.get("display_name", "") or "",
            doi=doi,
            url=f"https://doi.org/{doi}" if doi else (it.get("id") or ""),
            volume=str(biblio.get("volume") or ""),
            issue=str(biblio.get("issue") or ""),
            pages=pages,
        ))
    return out


def search_europepmc(ref: ParsedRef) -> list[Candidate]:
    query = f'DOI:"{ref.doi}"' if ref.doi else f'TITLE:"{ref.title}"'
    params = urllib.parse.urlencode({
        "query": query, "format": "json", "pageSize": 5, "resultType": "core",
    })
    data = http_get_json(
        f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{params}"
    )
    items = (data or {}).get("resultList", {}).get("result", [])
    if not items and not ref.doi:
        params = urllib.parse.urlencode({
            "query": ref.title, "format": "json", "pageSize": 5, "resultType": "core",
        })
        data = http_get_json(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{params}"
        )
        items = (data or {}).get("resultList", {}).get("result", [])
    out = []
    for it in items:
        journal = ((it.get("journalInfo") or {}).get("journal") or {}).get("title", "")
        authors = [
            a.get("fullName", "")
            for a in (it.get("authorList") or {}).get("author", []) or []
        ]
        doi = it.get("doi", "") or ""
        out.append(Candidate(
            source="Europe PMC",
            title=(it.get("title") or "").rstrip("."),
            authors=[a for a in authors if a],
            year=int(it["pubYear"]) if str(it.get("pubYear", "")).isdigit() else None,
            journal=journal,
            doi=doi,
            url=f"https://doi.org/{doi}" if doi else "",
            volume=str((it.get("journalInfo") or {}).get("volume", "") or ""),
            issue=str((it.get("journalInfo") or {}).get("issue", "") or ""),
            pages=str(it.get("pageInfo", "") or ""),
        ))
    return out


def search_semanticscholar(ref: ParsedRef) -> list[Candidate]:
    fields = "title,authors,year,venue,externalIds,url"
    if ref.doi:
        url = (
            "https://api.semanticscholar.org/graph/v1/paper/DOI:"
            + urllib.parse.quote(ref.doi, safe="")
            + f"?fields={fields}"
        )
        data = http_get_json(url)
        items = [data] if data and data.get("title") else []
    else:
        params = urllib.parse.urlencode(
            {"query": ref.title, "limit": 5, "fields": fields}
        )
        data = http_get_json(
            f"https://api.semanticscholar.org/graph/v1/paper/search?{params}"
        )
        items = (data or {}).get("data", []) or []
    out = []
    for it in items:
        doi = (it.get("externalIds") or {}).get("DOI", "") or ""
        out.append(Candidate(
            source="Semantic Scholar",
            title=it.get("title") or "",
            authors=[a.get("name", "") for a in it.get("authors", []) or []],
            year=it.get("year"),
            journal=it.get("venue", "") or "",
            doi=doi,
            url=it.get("url", "") or (f"https://doi.org/{doi}" if doi else ""),
        ))
    return out


def search_pubmed(ref: ParsedRef) -> list[Candidate]:
    term = f"{ref.doi}[doi]" if ref.doi else f'"{ref.title}"[Title]'
    params = urllib.parse.urlencode({
        "db": "pubmed", "term": term, "retmode": "json", "retmax": 5,
    })
    data = http_get_json(
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?{params}"
    )
    ids = (data or {}).get("esearchresult", {}).get("idlist", [])
    if not ids:
        return []
    params = urllib.parse.urlencode(
        {"db": "pubmed", "id": ",".join(ids), "retmode": "json"}
    )
    data = http_get_json(
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?{params}"
    )
    result = (data or {}).get("result", {})
    out = []
    for pid in ids:
        it = result.get(pid, {})
        if not it:
            continue
        doi = ""
        for aid in it.get("articleids", []) or []:
            if aid.get("idtype") == "doi":
                doi = aid.get("value", "")
        year_m = YEAR_RE.search(it.get("pubdate", "") or "")
        out.append(Candidate(
            source="PubMed",
            title=(it.get("title") or "").rstrip("."),
            authors=[a.get("name", "") for a in it.get("authors", []) or []],
            year=int(year_m.group(0)) if year_m else None,
            journal=it.get("fulljournalname") or it.get("source", "") or "",
            doi=doi,
            url=f"https://doi.org/{doi}" if doi else f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
            volume=str(it.get("volume", "") or ""),
            issue=str(it.get("issue", "") or ""),
            pages=str(it.get("pages", "") or ""),
        ))
    return out


# 某个数据库连续失败达到阈值后，本批剩余条目跳过它（熔断），
# 避免一个连不上的库拖慢整批（例如某库在当前网络下不可达）。
PROVIDER_FAILURES = {}
PROVIDER_LOCK = threading.Lock()
PROVIDER_FAILURE_LIMIT = 3


PROVIDERS = {
    "crossref": search_crossref,
    "openalex": search_openalex,
    "europepmc": search_europepmc,
    "semanticscholar": search_semanticscholar,
    "pubmed": search_pubmed,
}


# ---------------------------------------------------------------- 核查与评分

@dataclass
class CheckResult:
    index: int
    raw: str
    parsed_title: str = ""
    status: str = "not_found"
    confidence: float = 0.0
    title_similarity: float = 0.0
    source: str = ""
    doi: str = ""
    found_title: str = ""
    found_authors: str = ""
    found_year: int | None = None
    found_journal: str = ""
    url: str = ""
    mismatches: str = ""
    title_score: float = 0.0
    author_score: float = 0.0
    venue_score: float = 0.0
    year_score: float = 0.0
    author_pairs: str = ""
    retracted: bool = False
    corrected_reference: str = ""
    error: str = ""
    from_cache: bool = False


def score_candidate(ref: ParsedRef, cand: Candidate):
    """返回 (综合置信度, 题名相似度, 差异说明列表)。"""
    title_sim = similarity(ref.title, cand.title)
    mismatches = []
    score = title_sim * 0.75

    if ref.year and cand.year:
        if ref.year == cand.year:
            score += 0.10
        elif abs(ref.year - cand.year) == 1:
            score += 0.07
            mismatches.append(
                f"年份±1：原文 {ref.year} / 库中 {cand.year}（可能是在线优先出版与正式刊期之差）"
            )
        else:
            mismatches.append(f"年份：原文 {ref.year} / 库中 {cand.year}")
    elif cand.year:
        score += 0.05

    surname = first_author_surname(ref.authors)
    if surname and cand.authors:
        cand_surnames = [
            a.split(",")[0].strip() if "," in a else first_author_surname(a)
            for a in cand.authors
        ]
        if any(normalize(surname) == normalize(s) for s in cand_surnames if s):
            score += 0.10
        else:
            mismatches.append(
                f"作者：原文首作者 {surname} / 库中 {', '.join(cand.authors[:3])}"
            )
    elif cand.authors:
        score += 0.05

    if ref.journal and cand.journal:
        js = journal_similarity(ref.journal, cand.journal)
        score += 0.05 * js
        if js < 0.5:
            mismatches.append(f"刊名：原文 {ref.journal} / 库中 {cand.journal}")
    elif cand.journal:
        score += 0.025

    if ref.doi and cand.doi and ref.doi.lower() == cand.doi.lower():
        score = max(score, 0.99)

    return round(min(score, 1.0), 4), title_sim, mismatches


def format_authors_gbt(authors) -> str:
    names = []
    for a in authors:
        a = (a or "").strip()
        if not a:
            continue
        if re.search(r"[\u4e00-\u9fff]", a):
            names.append(re.sub(r"\s+", "", a))
            continue
        if "," in a:  # "Bray, Freddie" -> "Bray F"
            surname, given = [x.strip() for x in a.split(",", 1)]
            initials = "".join(
                w[0].upper() for w in re.split(r"[\s\-]+", given) if w
            )
            names.append(f"{surname} {initials}" if initials else surname)
            continue
        parts = a.split()
        if len(parts) == 1:
            names.append(parts[0])
        else:
            surname = parts[-1]
            initials = "".join(p[0].upper() for p in parts[:-1] if p)
            names.append(f"{surname} {initials}")
    if len(names) > 3:
        return ", ".join(names[:3]) + ", et al"
    return ", ".join(names)


def build_corrected(ref: ParsedRef, cand: Candidate) -> str:
    authors = format_authors_gbt(cand.authors) or ref.authors
    doc_type = ref.doc_type or "J"
    out = f"{authors}. {cand.title}[{doc_type}]."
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


def author_field_score(ref: ParsedRef, cand: Candidate):
    """作者字段分 + 配对明细。原文带 et al 时只核列出的作者。"""
    if not ref.authors or not cand.authors:
        return 0.0, ""
    listed = [a.strip() for a in re.split(r"[,，;；、]", ref.authors)
              if a.strip() and not re.search(r"et al", a, re.I)]
    cand_surnames = [
        (a.split(",")[0].strip() if "," in a else first_author_surname(a))
        for a in cand.authors
    ]
    pairs, matched = [], 0
    for a in listed:
        surname = first_author_surname(a)
        if not surname:  # 团体作者不参与比对，也不扣分
            matched += 1
            pairs.append(f"{a} → 团体作者，不比对")
            continue
        hit = ""
        for full, cs in zip(cand.authors, cand_surnames):
            if surname and normalize(surname) == normalize(cs):
                hit = full
                break
        if hit:
            matched += 1
            pairs.append(f"{a} → {hit}")
        else:
            pairs.append(f"{a} → 未匹配")
    score = matched / len(listed) if listed else 0.0
    return round(score, 4), "；".join(pairs)


def check_one(index: int, raw: str, databases,
              cancel=None) -> CheckResult:
    ref = parse_reference(raw)
    result = CheckResult(index=index, raw=raw, parsed_title=ref.title)
    if not ref.title and not ref.doi:
        result.status = "error"
        result.error = "无法从这条参考文献中解析出题名"
        return result

    best = None
    errors = []
    for db in databases:
        if cancel is not None and cancel.is_set():
            result.status = "error"
            result.error = "已取消"
            return result
        with PROVIDER_LOCK:
            if PROVIDER_FAILURES.get(db, 0) >= PROVIDER_FAILURE_LIMIT:
                continue
        try:
            candidates = PROVIDERS[db](ref)
            with PROVIDER_LOCK:
                PROVIDER_FAILURES[db] = 0
        except Exception as e:
            with PROVIDER_LOCK:
                PROVIDER_FAILURES[db] = PROVIDER_FAILURES.get(db, 0) + 1
            errors.append(f"{DB_LABELS[db]}: {e}")
            continue
        for cand in candidates:
            if not cand.title:
                continue
            score, title_sim, mismatches = score_candidate(ref, cand)
            if best is None or score > best[0]:
                best = (score, title_sim, mismatches, cand)
        # 题名近乎完全一致就是同一篇（年份/作者差异是核查结论本身，
        # 换个库也不会找到更像的），提前收工，不必把每个库都问一遍
        if best and best[1] >= 0.97:
            break
        if best and best[1] >= 0.93 and not any(
            m.startswith(("年份：", "作者：")) for m in best[2]
        ):
            break

    if best is None:
        result.status = "error" if errors else "not_found"
        result.error = "；".join(errors)
        return result

    score, title_sim, mismatches, cand = best
    result.confidence = score
    result.title_similarity = title_sim
    result.source = cand.source
    result.doi = cand.doi
    result.found_title = cand.title
    result.found_authors = "; ".join(cand.authors)
    result.found_year = cand.year
    result.found_journal = cand.journal
    result.url = cand.url
    result.mismatches = "；".join(mismatches)
    result.title_score = title_sim
    result.author_score, result.author_pairs = author_field_score(ref, cand)
    result.venue_score = round(journal_similarity(ref.journal, cand.journal), 4) \
        if ref.journal and cand.journal else 0.0
    result.year_score = 1.0 if (ref.year and cand.year and ref.year == cand.year) \
        else 0.7 if (ref.year and cand.year and abs(ref.year - cand.year) == 1) else 0.0
    result.retracted = cand.retracted
    if cand.retracted:
        result.mismatches = ("⚠ 该文献已被撤稿（Crossref 记录）；"
                             + result.mismatches).rstrip("；")
    result.corrected_reference = build_corrected(ref, cand)

    hard_mismatch = any(m.startswith(("年份：", "作者：")) for m in mismatches)
    if title_sim >= 0.93 and not hard_mismatch:
        result.status = "verified"
    elif title_sim >= 0.80:
        result.status = "partial"
    else:
        result.status = "not_found"
        # 未找到时不给“修正版”，避免把疑似条目误当正确答案
        result.corrected_reference = ""
    if errors:
        result.error = "；".join(errors)
    return result


# ---------------------------------------------------------------- 缓存

class Cache:
    def __init__(self, path: Path = CACHE_PATH):
        self.path = path
        self.lock = threading.Lock()
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            self.data = {}

    @staticmethod
    def key(raw: str, databases) -> str:
        return hashlib.sha1(
            (VERSION + "|" + raw.strip() + "|" + ",".join(sorted(databases))).encode("utf-8")
        ).hexdigest()

    def get(self, raw: str, databases):
        item = self.data.get(self.key(raw, databases))
        if not item:
            return None
        try:
            result = CheckResult(**item)
            result.from_cache = True
            return result
        except Exception:
            return None

    def put(self, result: CheckResult, databases):
        if result.status == "error":
            return
        with self.lock:
            self.data[self.key(result.raw, databases)] = asdict(result)

    def save(self):
        with self.lock:
            try:
                self.path.write_text(
                    json.dumps(self.data, ensure_ascii=False), encoding="utf-8"
                )
            except Exception:
                pass


# ---------------------------------------------------------------- 批量执行

def run_batch(refs, databases, workers: int = 8,
              use_cache: bool = True, cache=None,
              cancel=None, on_result=None, indices=None):
    """并发核查。on_result(result, done, total) 每完成一条回调一次。"""
    cache = cache if cache is not None else Cache()
    with PROVIDER_LOCK:
        PROVIDER_FAILURES.clear()
    indices = indices if indices is not None else list(range(len(refs)))
    raw_by_index = dict(zip(indices, refs))
    results = {}
    pending = []

    for idx, raw in zip(indices, refs):
        cached = cache.get(raw, databases) if use_cache else None
        if cached is not None:
            cached.index = idx
            results[idx] = cached
        else:
            pending.append((idx, raw))

    done = len(results)
    total = len(refs)
    if on_result:
        for r in results.values():
            on_result(r, done, total)

    if pending:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {
                pool.submit(check_one, idx, raw, databases, cancel): idx
                for idx, raw in pending
            }
            for fut in as_completed(futures):
                idx = futures[fut]
                try:
                    r = fut.result()
                except Exception as e:
                    r = CheckResult(index=idx, raw=raw_by_index[idx],
                                    status="error", error=str(e))
                results[idx] = r
                cache.put(r, databases)
                done += 1
                if on_result:
                    on_result(r, done, total)
                if cancel is not None and cancel.is_set():
                    for f in futures:
                        f.cancel()
                    break
    seen = {}
    for i in indices:
        r = results.get(i)
        if r is None:
            continue
        key = (r.doi.lower() if r.doi else normalize(r.parsed_title))
        if key and key in seen:
            note = f"与第 {seen[key] + 1} 条重复"
            r.mismatches = (r.mismatches + "；" + note).strip("；")
        elif key:
            seen[key] = i
    cache.save()
    return [results[i] for i in indices if i in results]


STATUS_LABELS = {
    "verified": "已验证",
    "partial": "部分匹配",
    "not_found": "未找到",
    "error": "出错",
}


def export_csv(results, path: Path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["序号", "状态", "置信度", "题名分", "作者分", "刊名分", "年份分", "来源", "DOI",
                    "原文", "解析题名", "库中题名", "库中作者", "库中年份",
                    "库中刊名", "链接", "字段差异", "修正版参考文献", "错误"])
        for r in sorted(results, key=lambda x: x.index):
            w.writerow([r.index + 1, STATUS_LABELS.get(r.status, r.status),
                        r.confidence, r.title_score, r.author_score,
                        r.venue_score, r.year_score, r.source, r.doi,
                        r.raw, r.parsed_title, r.found_title, r.found_authors,
                        r.found_year or "", r.found_journal, r.url,
                        r.mismatches, r.corrected_reference, r.error])


def export_corrected(results, path: Path):
    lines = []
    for r in sorted(results, key=lambda x: x.index):
        if r.corrected_reference:
            lines.append(f"[{r.index + 1}] {r.corrected_reference}")
        else:
            lines.append(
                f"[{r.index + 1}] {r.raw}  "
                f"【{STATUS_LABELS.get(r.status, r.status)}，未修正】"
            )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def export_bibtex(results, path: Path):
    lines = []
    for r in sorted(results, key=lambda x: x.index):
        if not r.found_title or r.status == "not_found":
            lines.append(f"% [{r.index + 1}] 未找到，未导出：{r.raw}")
            continue
        surname = first_author_surname(
            r.found_authors.split(";")[0] if r.found_authors else ""
        ) or "ref"
        key = f"{normalize(surname).replace(' ', '')}{r.found_year or ''}_{r.index + 1}"
        authors = " and ".join(
            a.strip() for a in r.found_authors.split(";") if a.strip()
        )
        lines += [
            f"@article{{{key},",
            f"  title = {{{r.found_title}}},",
            f"  author = {{{authors}}},",
            f"  journal = {{{r.found_journal}}},",
            f"  year = {{{r.found_year or ''}}},",
            f"  doi = {{{r.doi}}},",
            "}",
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- 命令行

def cli_main(argv) -> int:
    ap = argparse.ArgumentParser(description=f"{APP_NAME} {VERSION}")
    ap.add_argument("--cli", required=True, help="参考文献文本文件（.txt/.md/.docx）")
    ap.add_argument("--out", default="核查结果.csv", help="CSV 输出路径")
    ap.add_argument("--databases", default=",".join(DEFAULT_DATABASES),
                    help=f"逗号分隔，可选：{','.join(ALL_DATABASES)}")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-cache", action="store_true")
    args = ap.parse_args(argv)

    path = Path(args.cli)
    text = read_docx_text(path) if path.suffix.lower() == ".docx" \
        else path.read_text(encoding="utf-8")
    refs = split_references(text)
    databases = [d.strip() for d in args.databases.split(",") if d.strip() in PROVIDERS]
    print(f"共 {len(refs)} 条，数据库：{', '.join(DB_LABELS[d] for d in databases)}")
    start = time.time()

    def on_result(r, done, total):
        print(f"[{done}/{total}] {STATUS_LABELS.get(r.status, r.status)} "
              f"({r.confidence:.2f}) {r.parsed_title[:60]}")

    results = run_batch(refs, databases, workers=args.workers,
                        use_cache=not args.no_cache, on_result=on_result)
    export_csv(results, Path(args.out))
    counts = {s: sum(1 for r in results if r.status == s) for s in STATUS_LABELS}
    print(f"\n完成，用时 {time.time() - start:.1f} 秒："
          + "，".join(f"{STATUS_LABELS[s]} {n}" for s, n in counts.items() if n))
    print(f"结果已写入 {args.out}")
    return 0


# ---------------------------------------------------------------- 图形界面

def gui_main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f"{APP_NAME} {VERSION}")
    root.geometry("1180x760")
    root.minsize(900, 560)

    state = {
        "refs": [], "results": {}, "running": False,
        "cancel": threading.Event(), "queue": Queue(), "start": 0.0,
    }
    cache = Cache()

    bar = ttk.Frame(root, padding=6)
    bar.pack(fill="x")
    btn_import = ttk.Button(bar, text="导入文件 (.txt/.docx)")
    btn_import.pack(side="left", padx=2)
    btn_start = ttk.Button(bar, text="开始核查")
    btn_start.pack(side="left", padx=2)
    btn_second = ttk.Button(bar, text="第二轮补查（仅未找到/部分匹配，全部数据库）")
    btn_second.pack(side="left", padx=2)
    btn_stop = ttk.Button(bar, text="停止", state="disabled")
    btn_stop.pack(side="left", padx=2)
    ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=6)
    btn_csv = ttk.Button(bar, text="导出 CSV")
    btn_csv.pack(side="left", padx=2)
    btn_fixed = ttk.Button(bar, text="导出修正版参考文献")
    btn_fixed.pack(side="left", padx=2)
    btn_json = ttk.Button(bar, text="导出 JSON")
    btn_json.pack(side="left", padx=2)
    btn_bib = ttk.Button(bar, text="导出 BibTeX")
    btn_bib.pack(side="left", padx=2)

    opts = ttk.Frame(root, padding=(6, 0))
    opts.pack(fill="x")
    ttk.Label(opts, text="数据库：").pack(side="left")
    db_vars = {}
    for db in ALL_DATABASES:
        var = tk.BooleanVar(value=db in DEFAULT_DATABASES)
        db_vars[db] = var
        ttk.Checkbutton(opts, text=DB_LABELS[db], variable=var).pack(side="left")
    ttk.Label(opts, text="  并发：").pack(side="left")
    workers_var = tk.IntVar(value=8)
    ttk.Spinbox(opts, from_=1, to=16, width=4,
                textvariable=workers_var).pack(side="left")
    cache_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(opts, text="使用本地缓存（查过的秒出）",
                    variable=cache_var).pack(side="left", padx=8)

    paned = ttk.PanedWindow(root, orient="horizontal")
    paned.pack(fill="both", expand=True, padx=6, pady=6)

    left = ttk.Frame(paned)
    ttk.Label(left, text="参考文献（粘贴进来：GB/T、APA、BibTeX、RIS 均可；条数不限）").pack(anchor="w")
    input_text = tk.Text(left, wrap="word", undo=True)
    input_text.pack(fill="both", expand=True)
    paned.add(left, weight=2)

    right = ttk.Frame(paned)
    columns = ("idx", "status", "conf", "tscore", "ascore", "vscore", "source", "doi", "title")
    tree = ttk.Treeview(right, columns=columns, show="headings", height=18)
    for col, label, width in [
        ("idx", "#", 36), ("status", "状态", 76), ("conf", "置信度", 64),
        ("tscore", "题名分", 58), ("ascore", "作者分", 58),
        ("vscore", "刊名分", 58), ("source", "来源", 96),
        ("doi", "DOI", 170), ("title", "题名", 300),
    ]:
        tree.heading(col, text=label)
        tree.column(col, width=width,
                    anchor="w" if col in ("doi", "title") else "center")
    tree.tag_configure("verified", foreground="#1a7f37")
    tree.tag_configure("partial", foreground="#b25e09")
    tree.tag_configure("not_found", foreground="#c0392b")
    tree.tag_configure("error", foreground="#888888")
    tree.pack(fill="both", expand=True)
    ttk.Label(right, text="详情（点选一行查看；双击打开 DOI 链接）").pack(anchor="w")
    detail = tk.Text(right, wrap="word", height=10, state="disabled")
    detail.pack(fill="x")
    paned.add(right, weight=3)

    bottom = ttk.Frame(root, padding=6)
    bottom.pack(fill="x")
    progress = ttk.Progressbar(bottom, mode="determinate")
    progress.pack(fill="x")
    status_label = ttk.Label(bottom, text="就绪。粘贴参考文献后点「开始核查」。")
    status_label.pack(anchor="w")

    def selected_databases():
        return [db for db in ALL_DATABASES if db_vars[db].get()]

    def refresh_row(r):
        iid = str(r.index)
        values = (r.index + 1, STATUS_LABELS.get(r.status, r.status),
                  f"{r.confidence:.2f}", f"{r.title_score:.2f}",
                  f"{r.author_score:.2f}", f"{r.venue_score:.2f}",
                  r.source, r.doi, r.found_title or r.parsed_title)
        if tree.exists(iid):
            tree.item(iid, values=values, tags=(r.status,))
        else:
            tree.insert("", "end", iid=iid, values=values, tags=(r.status,))

    def show_detail(_event=None):
        sel = tree.selection()
        if not sel:
            return
        r = state["results"].get(int(sel[0]))
        if r is None:
            return
        lines = [
            f"原文：{r.raw}",
            f"状态：{STATUS_LABELS.get(r.status, r.status)}"
            f"（置信度 {r.confidence:.2f}，题名相似度 {r.title_similarity:.2f}）"
            + ("［缓存］" if r.from_cache else ""),
        ]
        if r.found_title:
            lines += [
                f"库中题名：{r.found_title}",
                f"库中作者：{r.found_authors}",
                f"库中年份/刊名：{r.found_year or ''} / {r.found_journal}",
                f"来源：{r.source}    DOI：{r.doi}",
                f"链接：{r.url}",
            ]
        lines.append(
            f"字段分：题名 {r.title_score:.2f} / 作者 {r.author_score:.2f} / "
            f"刊名 {r.venue_score:.2f} / 年份 {r.year_score:.2f}"
        )
        if r.author_pairs:
            lines.append(f"作者配对：{r.author_pairs}")
        if r.mismatches:
            lines.append(f"字段差异：{r.mismatches}")
        if r.corrected_reference:
            lines.append(f"修正版：{r.corrected_reference}")
        if r.error:
            lines.append(f"备注：{r.error}")
        detail.config(state="normal")
        detail.delete("1.0", "end")
        detail.insert("1.0", "\n".join(lines))
        detail.config(state="disabled")

    def open_link(_event=None):
        sel = tree.selection()
        if sel:
            r = state["results"].get(int(sel[0]))
            if r and r.url:
                import webbrowser
                webbrowser.open(r.url)

    tree.bind("<<TreeviewSelect>>", show_detail)
    tree.bind("<Double-1>", open_link)

    def set_running(running: bool):
        state["running"] = running
        btn_start.config(state="disabled" if running else "normal")
        btn_second.config(state="disabled" if running else "normal")
        btn_import.config(state="disabled" if running else "normal")
        btn_stop.config(state="normal" if running else "disabled")

    def start_check(second_round: bool = False):
        if state["running"]:
            return
        if second_round:
            if not state["results"]:
                messagebox.showinfo(APP_NAME, "先跑一轮核查，第二轮只补查没查到的。")
                return
            targets = [(i, state["refs"][i])
                       for i, r in sorted(state["results"].items())
                       if r.status in ("not_found", "partial", "error")]
            if not targets:
                messagebox.showinfo(APP_NAME, "全部已验证，没有需要补查的。")
                return
            databases = ALL_DATABASES[:]
            use_cache = False
            indices = [i for i, _ in targets]
            refs = [raw for _, raw in targets]
        else:
            refs = split_references(input_text.get("1.0", "end"))
            if not refs:
                messagebox.showinfo(APP_NAME, "先粘贴或导入参考文献。")
                return
            databases = selected_databases()
            if not databases:
                messagebox.showinfo(APP_NAME, "至少勾选一个数据库。")
                return
            use_cache = cache_var.get()
            indices = list(range(len(refs)))
            state["refs"] = refs
            state["results"] = {}
            tree.delete(*tree.get_children())

        state["cancel"] = threading.Event()
        state["start"] = time.time()
        progress.config(maximum=len(refs), value=0)
        set_running(True)
        status_label.config(
            text=f"{'第二轮补查' if second_round else '核查'}中：共 {len(refs)} 条，"
                 f"数据库 {', '.join(DB_LABELS[d] for d in databases)} …"
        )

        def worker():
            def on_result(r, done, total):
                state["queue"].put(("result", r, done, total))
            try:
                run_batch(refs, databases, workers=workers_var.get(),
                          use_cache=use_cache, cache=cache,
                          cancel=state["cancel"], on_result=on_result,
                          indices=indices)
            finally:
                state["queue"].put(("done", None, len(refs), len(refs)))

        threading.Thread(target=worker, daemon=True).start()

    def counts_text():
        counts = {s: sum(1 for x in state["results"].values() if x.status == s)
                  for s in STATUS_LABELS}
        return "，".join(f"{STATUS_LABELS[s]} {n}"
                         for s, n in counts.items() if n)

    def poll_queue():
        try:
            while True:
                kind, r, done, total = state["queue"].get_nowait()
                if kind == "result":
                    state["results"][r.index] = r
                    refresh_row(r)
                    progress.config(value=done)
                    elapsed = time.time() - state["start"]
                    eta = elapsed / done * (total - done) if done else 0
                    status_label.config(text=(
                        f"进度 {done}/{total}，已用 {elapsed:.0f} 秒"
                        + (f"，预计还需 {eta:.0f} 秒" if done < total else "")
                        + "；" + counts_text()
                    ))
                elif kind == "done":
                    set_running(False)
                    elapsed = time.time() - state["start"]
                    cancelled = state["cancel"].is_set()
                    status_label.config(text=(
                        ("已停止。" if cancelled else "完成。")
                        + f"共 {len(state['results'])} 条，用时 {elapsed:.0f} 秒；"
                        + counts_text()
                        + "。未找到的可以点「第二轮补查」换全部数据库再查。"
                    ))
        except Empty:
            pass
        root.after(120, poll_queue)

    def do_import():
        path = filedialog.askopenfilename(
            title="导入参考文献",
            filetypes=[("参考文献文件", "*.txt *.md *.docx *.bib *.ris"),
                       ("所有文件", "*.*")],
        )
        if not path:
            return
        p = Path(path)
        try:
            text = read_docx_text(p) if p.suffix.lower() == ".docx" \
                else p.read_text(encoding="utf-8")
        except Exception as e:
            messagebox.showerror(APP_NAME, f"读取失败：{e}")
            return
        input_text.delete("1.0", "end")
        input_text.insert("1.0", text)
        refs = split_references(text)
        status_label.config(text=f"已导入 {p.name}，识别出 {len(refs)} 条参考文献。")

    def require_results():
        if not state["results"]:
            messagebox.showinfo(APP_NAME, "还没有核查结果，先跑一轮。")
            return None
        return [state["results"][i] for i in sorted(state["results"])]

    def do_export(kind: str):
        results = require_results()
        if results is None:
            return
        ext = {"csv": ".csv", "fixed": ".txt", "json": ".json", "bib": ".bib"}[kind]
        path = filedialog.asksaveasfilename(
            title="导出", defaultextension=ext,
            initialfile=f"参考文献核查结果{ext}",
            filetypes=[("文件", f"*{ext}")],
        )
        if not path:
            return
        if kind == "csv":
            export_csv(results, Path(path))
        elif kind == "fixed":
            export_corrected(results, Path(path))
        elif kind == "bib":
            export_bibtex(results, Path(path))
        else:
            Path(path).write_text(
                json.dumps([asdict(r) for r in results],
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        status_label.config(text=f"已导出到 {path}")

    btn_import.config(command=do_import)
    btn_start.config(command=lambda: start_check(False))
    btn_second.config(command=lambda: start_check(True))
    btn_stop.config(command=lambda: state["cancel"].set())
    btn_csv.config(command=lambda: do_export("csv"))
    btn_fixed.config(command=lambda: do_export("fixed"))
    btn_json.config(command=lambda: do_export("json"))
    btn_bib.config(command=lambda: do_export("bib"))

    root.after(120, poll_queue)
    root.mainloop()


if __name__ == "__main__":
    if "--cli" in sys.argv:
        sys.exit(cli_main(sys.argv[1:]))
    gui_main()
