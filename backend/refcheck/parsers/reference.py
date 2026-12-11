"""多格式脏数据解析器：GB/T 7714 / APA / BibTeX / RIS / docx。

设计原则：解析失败也要尽量给出题名（兜底取最长句段），
因为题名是后续多库检索的主键；解析不出的条目由引擎标 error，
绝不编造字段。
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from ..models import ParsedReference

def clean_title(s: str) -> str:
    """剥离 Crossref 题名里混入的 <i> 等 HTML 标签。"""
    s = re.sub(r"<[^>]+>", " ", s or "")
    return re.sub(r"\s+", " ", s).strip()


DOI_RE = re.compile(r"10\.\d{4,9}/[^\s,;，；\]\)）]+")
YEAR_RE = re.compile(r"(?:19|20)\d{2}")
NUMBERING_RE = re.compile(r"^(\[\d+\]|\d+[\.\)、])\s*")


def split_authors(text: str) -> list[str]:
    parts = re.split(r"[,，;；、]|\band\b|&", text or "")
    return [
        p.strip()
        for p in parts
        if p.strip() and not re.search(r"et al", p, re.I)
    ]


def parse_reference(raw: str) -> ParsedReference:
    """解析单条参考文献文本（GB/T 7714 优先，其次 APA，最后兜底）。"""
    text = re.sub(r"\s+", " ", raw).strip()
    text = NUMBERING_RE.sub("", text)
    ref = ParsedReference(raw=raw.strip())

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
        ref.authors = split_authors(m.group("authors"))
        ref.title = m.group("title").strip().rstrip(".。")
        ref.doc_type = m.group("type").upper()
        jm = re.match(
            r"^(?P<journal>.+?)[,，]\s*(?P<year>(?:19|20)\d{2})"
            r"(?:[,，]\s*(?P<vol>\d+)(?:\((?P<issue>[^)]+)\))?)?"
            r"(?:\s*[:：]\s*(?P<pages>[0-9A-Za-z\.\-–—]+))?",
            m.group("rest"),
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
        ref.authors = split_authors(m.group("authors"))
        ref.year = int(m.group("year"))
        ref.title = m.group("title").strip()
        jm = re.match(
            r"^(?P<journal>.+?)[,，]\s*(?P<vol>\d+)"
            r"(?:\((?P<issue>[^)]+)\))?(?:[,，]\s*(?P<pages>[0-9\-–—]+))?",
            m.group("rest"),
        )
        if jm:
            ref.journal = jm.group("journal").strip()
            ref.volume = jm.group("vol")
            ref.issue = jm.group("issue") or ""
            ref.pages = jm.group("pages") or ""
        return ref

    # 兜底：按句号切分取最长一段当题名，年份取最后一个出现的
    parts = [p.strip() for p in re.split(r"[\.。]\s+", text) if p.strip()]
    if parts:
        ref.title = max(parts, key=len).rstrip(".。")
        if parts[0] != ref.title:
            ref.authors = split_authors(parts[0])
    years = YEAR_RE.findall(text)
    if years:
        ref.year = int(years[-1])
    return ref


def split_references(text: str) -> list[ParsedReference]:
    """把粘贴/导入的整段文本切成一条条参考文献并解析。

    兼容：BibTeX、RIS、编号列表（含换行折断续行）、空行分段、逐行列表。
    """
    if re.search(r"@\w+\s*\{", text):
        refs = parse_bibtex(text)
        if refs:
            return refs
    if re.search(r"^TY  - ", text, re.M):
        refs = parse_ris(text)
        if refs:
            return refs

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.strip() for ln in text.split("\n")]
    numbered = [ln for ln in lines if NUMBERING_RE.match(ln)]
    raws: list[str] = []
    if len(numbered) >= 2:
        current = ""
        for ln in lines:
            if not ln:
                continue
            if NUMBERING_RE.match(ln):
                if current:
                    raws.append(current)
                current = ln
            else:  # 续行：换行折断的同一条
                current = f"{current} {ln}" if current else ln
        if current:
            raws.append(current)
    else:
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
        if len(blocks) >= 2 and all(len(b) > 30 for b in blocks):
            raws = [re.sub(r"\s*\n\s*", " ", b) for b in blocks]
        else:
            raws = [ln for ln in lines if len(ln) > 15]
    return [parse_reference(r) for r in raws]


def parse_bibtex(text: str) -> list[ParsedReference]:
    refs: list[ParsedReference] = []
    for m in re.finditer(r"@(\w+)\s*\{[^,]+,(.*?)\n\}", text, re.S):
        body = m.group(2)
        fields: dict[str, str] = {}
        for fm in re.finditer(
            r"(\w+)\s*=\s*[\{\"](.*?)[\}\"]\s*(?:[,\n]|$)", body, re.S
        ):
            fields[fm.group(1).lower()] = re.sub(
                r"\s+", " ", fm.group(2)
            ).strip(" {}")
        if not fields.get("title"):
            continue
        year = fields.get("year", "")
        refs.append(
            ParsedReference(
                raw=m.group(0).strip(),
                authors=[
                    a.strip()
                    for a in fields.get("author", "").split(" and ")
                    if a.strip()
                ],
                title=fields["title"],
                journal=fields.get("journal") or fields.get("booktitle", ""),
                year=int(year) if year.isdigit() else None,
                volume=fields.get("volume", ""),
                issue=fields.get("number", ""),
                pages=fields.get("pages", "").replace("--", "-"),
                doi=fields.get("doi", ""),
                doc_type="J",
            )
        )
    return refs


def parse_ris(text: str) -> list[ParsedReference]:
    refs: list[ParsedReference] = []
    cur: dict = {}
    raw_lines: list[str] = []

    def flush() -> None:
        if cur.get("TI"):
            year = (cur.get("PY") or "")[:4]
            refs.append(
                ParsedReference(
                    raw="\n".join(raw_lines),
                    authors=list(cur.get("AU", [])),
                    title=cur["TI"],
                    journal=cur.get("JO", ""),
                    year=int(year) if year.isdigit() else None,
                    volume=cur.get("VL", ""),
                    issue=cur.get("IS", ""),
                    pages=cur.get("SP", "")
                    + (f"-{cur['EP']}" if cur.get("EP") else ""),
                    doi=cur.get("DO", ""),
                    doc_type="J",
                )
            )

    for line in text.splitlines():
        m = re.match(r"^([A-Z][A-Z0-9])  - (.*)$", line.strip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            cur, raw_lines = {}, [line.strip()]
            continue
        raw_lines.append(line.strip())
        if tag == "ER":
            flush()
            cur, raw_lines = {}, []
        elif tag == "AU":
            cur.setdefault("AU", []).append(val)
        else:
            cur[tag] = val
    flush()
    return refs


def read_docx_text(path: str | Path) -> str:
    """用标准库读 .docx 正文（zip + XML），零第三方依赖。"""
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
