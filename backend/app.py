"""引真 RefCheck 入口：PyWebView 桌面窗口 + --cli 批量核查模式。

用法：
    python backend/app.py                              # 打开桌面窗口
    python backend/app.py --cli refs.txt --out result.csv
    RefCheck.exe --cli refs.txt --out result.csv       # 打包后同样支持
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from refcheck.engine import VerifyEngine  # noqa: E402
from refcheck.exporters import EXPORTERS  # noqa: E402
from refcheck.models import ParsedReference, VerifyOptions  # noqa: E402
from refcheck.parsers import read_docx_text, split_references  # noqa: E402
from refcheck.storage import ResultCache  # noqa: E402

SUPPORTED_SUFFIXES = {".txt", ".md", ".docx", ".bib", ".ris"}


def read_input_file(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        return read_docx_text(path)
    return path.read_text(encoding="utf-8", errors="replace")


def _ref_from_dict(data: dict) -> ParsedReference:
    return ParsedReference(
        raw=data.get("raw", ""),
        authors=data.get("authors", []),
        title=data.get("title", ""),
        journal=data.get("journal", ""),
        year=data.get("year"),
        volume=data.get("volume", ""),
        issue=data.get("issue", ""),
        pages=data.get("pages", ""),
        doi=data.get("doi", ""),
        doc_type=data.get("doc_type", ""),
    )


class Api:
    """暴露给前端的 PyWebView API（契约见 frontend/src/types/api.ts）。"""

    def __init__(self) -> None:
        self._window = None
        self._engine: VerifyEngine | None = None
        self._cache = ResultCache()

    def _bind(self, window) -> None:
        self._window = window

    # ------------------------------------------------------------ 前端调用

    def parse_preview(self, text: str) -> list[dict]:
        return [r.to_dict() for r in split_references(text or "")]

    def parse_file_content(self, name: str, text: str) -> list[dict]:
        """拖拽导入：前端读文本文件内容后传进来解析（docx 走 import_file）。"""
        return self.parse_preview(text)

    def import_file(self) -> list[dict]:
        import webview

        picked = self._window.create_file_dialog(
            webview.OPEN_DIALOG,
            file_types=(
                "参考文献 (*.txt;*.md;*.docx;*.bib;*.ris)",
                "所有文件 (*.*)",
            ),
        )
        if not picked:
            return []
        text = read_input_file(Path(picked[0]))
        return [r.to_dict() for r in split_references(text)]

    def verify(self, refs: list[dict], options: dict) -> list[dict]:
        opts = VerifyOptions(
            databases=options.get("databases") or ["crossref", "openalex", "europepmc"],
            second_round_databases=options.get("second_round_databases")
            or ["semanticscholar", "pubmed"],
            concurrency=int(options.get("concurrency") or 8),
            timeout_seconds=float(options.get("timeout_seconds") or 15),
            circuit_breaker_threshold=int(
                options.get("circuit_breaker_threshold") or 5
            ),
        )
        parsed = [_ref_from_dict(r) for r in refs]

        log_path = Path.home() / ".refcheck" / "refcheck.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)

        def push(payload: dict) -> None:
            if self._window is not None:
                self._window.evaluate_js(
                    "window.__refcheck_progress && "
                    f"window.__refcheck_progress({json.dumps(payload, ensure_ascii=False)})"
                )

        def on_log(line: str) -> None:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            push({"log": line})

        self._engine = VerifyEngine(options=opts, cache=self._cache, on_log=on_log)

        def on_progress(event) -> None:
            push(
                {
                    "done": event.done,
                    "total": event.total,
                    "eta_seconds": event.eta_seconds,
                    "circuit_broken": event.circuit_broken,
                    "log": event.log,
                }
            )

        results = self._engine.run_batch(parsed, on_progress=on_progress)
        return [r.to_dict() for r in results]

    def stop(self) -> None:
        if self._engine is not None:
            self._engine.stop()

    def export_results(self, results: list[dict], fmt: str) -> str:
        import webview

        exporter, default_name = EXPORTERS[fmt]
        picked = self._window.create_file_dialog(
            webview.SAVE_DIALOG, save_filename=default_name
        )
        if not picked:
            return ""
        path = Path(picked if isinstance(picked, str) else picked[0])
        # 前端回传的是 dict，重建为 CheckResult 供导出器使用
        from refcheck.models import AuthorPair, CheckResult, FieldScores

        rebuilt = []
        for d in results:
            rebuilt.append(
                CheckResult(
                    index=d["index"],
                    raw=d["raw"],
                    parsed=_ref_from_dict(d["parsed"]),
                    status=d["status"],
                    confidence=d["confidence"],
                    scores=FieldScores(**d["scores"]),
                    author_pairs=[AuthorPair(**p) for p in d["author_pairs"]],
                    source=d["source"],
                    doi=d["doi"],
                    found_title=d["found_title"],
                    found_authors=d["found_authors"],
                    found_year=d["found_year"],
                    found_journal=d["found_journal"],
                    url=d["url"],
                    mismatches=d["mismatches"],
                    retracted=d["retracted"],
                    duplicate_of=d["duplicate_of"],
                    corrected_reference=d["corrected_reference"],
                    error=d["error"],
                    from_cache=d["from_cache"],
                )
            )
        encoding = "utf-8-sig" if fmt == "csv" else "utf-8"
        path.write_text(exporter(rebuilt), encoding=encoding)
        return str(path)

    def copy_to_clipboard(self, text: str) -> None:
        if self._window is not None:
            self._window.evaluate_js(
                f"navigator.clipboard && navigator.clipboard.writeText({json.dumps(text)})"
            )


def _frontend_index() -> Path:
    """定位前端构建产物：打包后在 _MEIPASS，开发时在 frontend/dist。"""
    bundle = getattr(sys, "_MEIPASS", None)
    candidates = []
    if bundle:
        candidates.append(Path(bundle) / "frontend" / "dist" / "index.html")
    candidates.append(
        Path(__file__).resolve().parent.parent / "frontend" / "dist" / "index.html"
    )
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError(
        "未找到前端构建产物，请先在 frontend/ 执行 npm install && npm run build"
    )


def gui_main() -> int:
    import webview

    api = Api()
    window = webview.create_window(
        "引真 RefCheck · 参考文献核查",
        url=str(_frontend_index()),
        js_api=api,
        width=1280,
        height=860,
        min_size=(960, 640),
    )
    api._bind(window)
    webview.start()
    return 0


def cli_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="引真 RefCheck 批量核查")
    parser.add_argument("--cli", required=True, help="输入文件（txt/md/docx/bib/ris）")
    parser.add_argument("--out", default="result.csv", help="输出文件")
    parser.add_argument(
        "--format", choices=list(EXPORTERS), default="csv", help="导出格式"
    )
    parser.add_argument("--concurrency", type=int, default=8)
    args = parser.parse_args(argv)

    refs = split_references(read_input_file(Path(args.cli)))
    if not refs:
        print("未解析出任何参考文献", file=sys.stderr)
        return 1
    engine = VerifyEngine(
        options=VerifyOptions(concurrency=args.concurrency),
        cache=ResultCache(),
    )

    def on_progress(event) -> None:
        eta = f"，预计剩余 {event.eta_seconds:.0f} 秒" if event.eta_seconds else ""
        broken = (
            f"，已熔断跳过：{', '.join(event.circuit_broken)}"
            if event.circuit_broken
            else ""
        )
        print(f"\r核查进度 {event.done}/{event.total}{eta}{broken}", end="", flush=True)

    results = engine.run_batch(refs, on_progress=on_progress)
    print()
    exporter, _ = EXPORTERS[args.format]
    encoding = "utf-8-sig" if args.format == "csv" else "utf-8"
    Path(args.out).write_text(exporter(results), encoding=encoding)
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    print(
        f"完成：共 {len(results)} 条，已验证 {counts.get('verified', 0)}，"
        f"部分匹配 {counts.get('partial', 0)}，未找到 {counts.get('not_found', 0)}。"
        f"结果已写入 {args.out}"
    )
    return 0


if __name__ == "__main__":
    if "--cli" in sys.argv:
        raise SystemExit(cli_main(sys.argv[1:]))
    raise SystemExit(gui_main())
