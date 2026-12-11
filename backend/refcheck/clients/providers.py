"""五大公开学术数据库客户端。全部本机直连，无自有后端、无遥测。

每个 provider 签名统一：(ref, http) -> list[Candidate]，
有 DOI 时按 DOI 精确查，否则按题名检索取前 5 条候选。
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Callable

from ..parsers.reference import clean_title
from ..models import Candidate, ParsedReference
from ..parsers.reference import YEAR_RE
from .base import CONTACT_MAILTO, HttpClient

Provider = Callable[[ParsedReference, HttpClient], list[Candidate]]

PROVIDER_LABELS = {
    "crossref": "Crossref",
    "openalex": "OpenAlex",
    "europepmc": "Europe PMC",
    "semanticscholar": "Semantic Scholar",
    "pubmed": "PubMed",
}


def search_crossref(ref: ParsedReference, http: HttpClient) -> list[Candidate]:
    if ref.doi:
        data = http.get_json(
            "https://api.crossref.org/works/" + urllib.parse.quote(ref.doi, safe=""),
            provider="crossref",
        )
        items = [data["message"]] if data and data.get("message") else []
    else:
        params = urllib.parse.urlencode(
            {
                "query.title": ref.title,
                "mailto": CONTACT_MAILTO,
                "rows": 5,
                "select": "DOI,title,author,published,issued,container-title,"
                "volume,issue,page,URL,update-to",
            }
        )
        data = http.get_json(f"https://api.crossref.org/works?{params}", provider="crossref")
        items = (data or {}).get("message", {}).get("items", [])
    out: list[Candidate] = []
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
        out.append(
            Candidate(
                title=clean_title((it.get("title") or [""])[0]),
                authors=authors,
                journal=(it.get("container-title") or [""])[0],
                year=year,
                volume=str(it.get("volume", "") or ""),
                issue=str(it.get("issue", "") or ""),
                pages=str(it.get("page", "") or ""),
                doi=it.get("DOI", ""),
                url=it.get("URL", ""),
                source="Crossref",
                retracted=any(
                    str(u.get("type", "")).lower() in ("retraction", "withdrawal")
                    for u in it.get("update-to", []) or []
                ),
            )
        )
    return out


def search_openalex(ref: ParsedReference, http: HttpClient) -> list[Candidate]:
    if ref.doi:
        url = "https://api.openalex.org/works/doi:" + urllib.parse.quote(
            ref.doi, safe=""
        )
        data = http.get_json(url, provider="openalex")
        items = [data] if data and data.get("id") else []
    else:
        params = urllib.parse.urlencode(
            {
                "search": ref.title,
                "mailto": CONTACT_MAILTO,
                "per-page": 5,
                "select": "id,doi,title,authorships,publication_year,"
                "primary_location,biblio",
            }
        )
        data = http.get_json(f"https://api.openalex.org/works?{params}", provider="openalex")
        items = (data or {}).get("results", [])
    out: list[Candidate] = []
    for it in items:
        loc = (it.get("primary_location") or {}).get("source") or {}
        biblio = it.get("biblio") or {}
        pages = ""
        if biblio.get("first_page"):
            pages = str(biblio["first_page"])
            if biblio.get("last_page"):
                pages += f"-{biblio['last_page']}"
        doi = (it.get("doi") or "").replace("https://doi.org/", "")
        out.append(
            Candidate(
                title=it.get("title") or "",
                authors=[
                    a.get("author", {}).get("display_name", "")
                    for a in it.get("authorships", []) or []
                ],
                journal=loc.get("display_name", "") or "",
                year=it.get("publication_year"),
                volume=str(biblio.get("volume") or ""),
                issue=str(biblio.get("issue") or ""),
                pages=pages,
                doi=doi,
                url=f"https://doi.org/{doi}" if doi else (it.get("id") or ""),
                source="OpenAlex",
            )
        )
    return out


def search_europepmc(ref: ParsedReference, http: HttpClient) -> list[Candidate]:
    def query(q: str) -> list[dict]:
        params = urllib.parse.urlencode(
            {"query": q, "format": "json", "pageSize": 5, "resultType": "core"}
        )
        data = http.get_json(
            f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{params}",
            provider="europepmc",
        )
        return (data or {}).get("resultList", {}).get("result", [])

    items = query(f'DOI:"{ref.doi}"' if ref.doi else f'TITLE:"{ref.title}"')
    if not items and not ref.doi:
        items = query(ref.title)
    out: list[Candidate] = []
    for it in items:
        journal = ((it.get("journalInfo") or {}).get("journal") or {}).get(
            "title", ""
        )
        authors = [
            a.get("fullName", "")
            for a in (it.get("authorList") or {}).get("author", []) or []
        ]
        doi = it.get("doi", "") or ""
        out.append(
            Candidate(
                title=(it.get("title") or "").rstrip("."),
                authors=[a for a in authors if a],
                journal=journal,
                year=int(it["pubYear"])
                if str(it.get("pubYear", "")).isdigit()
                else None,
                volume=str((it.get("journalInfo") or {}).get("volume", "") or ""),
                issue=str((it.get("journalInfo") or {}).get("issue", "") or ""),
                pages=str(it.get("pageInfo", "") or ""),
                doi=doi,
                url=f"https://doi.org/{doi}" if doi else "",
                source="Europe PMC",
            )
        )
    return out


def search_semanticscholar(
    ref: ParsedReference, http: HttpClient
) -> list[Candidate]:
    fields = "title,authors,year,venue,externalIds,url"
    if ref.doi:
        url = (
            "https://api.semanticscholar.org/graph/v1/paper/DOI:"
            + urllib.parse.quote(ref.doi, safe="")
            + f"?fields={fields}"
        )
        data = http.get_json(url, provider="semanticscholar")
        items = [data] if data and data.get("title") else []
    else:
        params = urllib.parse.urlencode(
            {"query": ref.title, "limit": 5, "fields": fields}
        )
        data = http.get_json(
            f"https://api.semanticscholar.org/graph/v1/paper/search?{params}",
            provider="semanticscholar",
        )
        items = (data or {}).get("data", []) or []
    out: list[Candidate] = []
    for it in items:
        doi = (it.get("externalIds") or {}).get("DOI", "") or ""
        out.append(
            Candidate(
                title=it.get("title") or "",
                authors=[a.get("name", "") for a in it.get("authors", []) or []],
                journal=it.get("venue", "") or "",
                year=it.get("year"),
                doi=doi,
                url=it.get("url", "") or (f"https://doi.org/{doi}" if doi else ""),
                source="Semantic Scholar",
            )
        )
    return out


def search_pubmed(ref: ParsedReference, http: HttpClient) -> list[Candidate]:
    term = f"{ref.doi}[doi]" if ref.doi else f'"{ref.title}"[Title]'
    params = urllib.parse.urlencode(
        {"db": "pubmed", "term": term, "retmode": "json", "retmax": 5}
    )
    data = http.get_json(
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?{params}",
        provider="pubmed",
    )
    ids = (data or {}).get("esearchresult", {}).get("idlist", [])
    if not ids:
        return []
    params = urllib.parse.urlencode(
        {"db": "pubmed", "id": ",".join(ids), "retmode": "json"}
    )
    data = http.get_json(
        f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?{params}",
        provider="pubmed",
    )
    result = (data or {}).get("result", {})
    out: list[Candidate] = []
    for pid in ids:
        it = result.get(pid, {})
        if not it:
            continue
        doi = ""
        for aid in it.get("articleids", []) or []:
            if aid.get("idtype") == "doi":
                doi = aid.get("value", "")
        year_m = YEAR_RE.search(it.get("pubdate", "") or "")
        out.append(
            Candidate(
                title=(it.get("title") or "").rstrip("."),
                authors=[a.get("name", "") for a in it.get("authors", []) or []],
                journal=it.get("fulljournalname") or it.get("source", "") or "",
                year=int(year_m.group(0)) if year_m else None,
                volume=str(it.get("volume", "") or ""),
                issue=str(it.get("issue", "") or ""),
                pages=str(it.get("pages", "") or ""),
                doi=doi,
                url=f"https://doi.org/{doi}"
                if doi
                else f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                source="PubMed",
            )
        )
    return out


PROVIDERS: dict[str, Provider] = {
    "crossref": search_crossref,
    "openalex": search_openalex,
    "europepmc": search_europepmc,
    "semanticscholar": search_semanticscholar,
    "pubmed": search_pubmed,
}
