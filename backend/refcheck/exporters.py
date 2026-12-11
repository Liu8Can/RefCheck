"""多格式导出：CSV / GB/T 7714 修正版 / BibTeX / JSON。

修正版与 BibTeX 自动跳过 not_found 条目（防二次幻觉红线在导出层再守一次）。
"""
from __future__ import annotations

import csv
import io
import json
import re

from .models import CheckResult

STATUS_LABELS = {
    "verified": "已验证",
    "partial": "部分匹配",
    "not_found": "未找到",
    "error": "解析失败",
}


def export_csv(results: list[CheckResult]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "序号", "状态", "置信度", "题名分", "作者分", "刊名分", "年份分",
            "原始参考文献", "解析题名", "匹配题名", "匹配作者", "匹配年份",
            "匹配刊名", "DOI", "来源", "差异说明", "作者配对", "撤稿",
            "重复于", "修正版参考文献",
        ]
    )
    for r in results:
        writer.writerow(
            [
                r.index + 1,
                STATUS_LABELS.get(r.status, r.status),
                f"{r.confidence:.3f}",
                f"{r.scores.title:.3f}",
                f"{r.scores.author:.3f}",
                f"{r.scores.venue:.3f}",
                f"{r.scores.year:.3f}",
                r.raw,
                r.parsed.title,
                r.found_title,
                "; ".join(r.found_authors),
                r.found_year or "",
                r.found_journal,
                r.doi,
                r.source,
                "；".join(r.mismatches),
                "；".join(
                    f"{p.input_author} → {p.matched_author or '未匹配'}"
                    for p in r.author_pairs
                ),
                "是" if r.retracted else "",
                (r.duplicate_of + 1) if r.duplicate_of is not None else "",
                r.corrected_reference,
            ]
        )
    return buf.getvalue()


def export_corrected(results: list[CheckResult]) -> str:
    lines = []
    n = 0
    for r in results:
        if r.status == "not_found" or not r.corrected_reference:
            continue
        n += 1
        lines.append(f"[{n}] {r.corrected_reference}")
    return "\n".join(lines) + ("\n" if lines else "")


def _bibtex_key(r: CheckResult) -> str:
    surname = ""
    if r.found_authors:
        first = r.found_authors[0]
        surname = first.split(",")[0].split()[-1] if first else ""
    surname = re.sub(r"[^A-Za-z]", "", surname).lower() or "ref"
    return f"{surname}{r.found_year or ''}_{r.index + 1}"


def export_bibtex(results: list[CheckResult]) -> str:
    entries = []
    for r in results:
        if r.status == "not_found" or not r.found_title:
            continue
        fields = [
            ("title", r.found_title),
            ("author", " and ".join(r.found_authors)),
            ("journal", r.found_journal),
            ("year", str(r.found_year or "")),
            ("doi", r.doi),
        ]
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
        entries.append(f"@article{{{_bibtex_key(r)},\n{body}\n}}")
    return "\n\n".join(entries) + ("\n" if entries else "")


def export_json(results: list[CheckResult]) -> str:
    return json.dumps(
        [r.to_dict() for r in results], ensure_ascii=False, indent=2
    )


EXPORTERS = {
    "csv": (export_csv, "核查结果.csv"),
    "gbt7714": (export_corrected, "修正版参考文献.txt"),
    "bibtex": (export_bibtex, "references.bib"),
    "json": (export_json, "核查结果.json"),
}
