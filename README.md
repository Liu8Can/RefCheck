# 引真 RefCheck v3 · 本地参考文献核查工具

纯本地运行、无账号、无遥测。客户端本机直连 Crossref、OpenAlex、Europe PMC、
Semantic Scholar、PubMed 公开接口，核查参考文献真伪与字段错误，
给出 DOI 与 GB/T 7714 修正版。判定为「未找到」的条目绝不生成修正版。

## 项目结构

```
refcheck-v3/
├── backend/
│   ├── refcheck/
│   │   ├── models.py          # 前后端共享数据模型（与 TS 契约对应）
│   │   ├── parsers/           # GB/T 7714 / APA / BibTeX / RIS / docx 解析
│   │   ├── clients/           # 五大数据库客户端 + HTTP 层 + 熔断器
│   │   ├── engine/            # 逐字段评分、三档判定、去重、撤稿标记
│   │   └── storage/           # SQLite 本地缓存
│   └── app.py                 # PyWebView 入口 + --cli 批量模式（第 3 步）
├── frontend/
│   └── src/
│       ├── types/api.ts       # TypeScript 契约（与 models.py 对应）
│       └── components/        # React + Tailwind + Shadcn/UI 界面（第 3 步）
├── tests/                     # pytest 单元测试
└── pyproject.toml
```

## 前后端契约

后端方法经 PyWebView 的 `window.pywebview.api` 暴露，全部返回 JSON 对象；
类型定义见 `frontend/src/types/api.ts`，Python 侧见 `backend/refcheck/models.py`，
字段一一对应（`ParsedReference` / `CheckResult` / `FieldScores` /
`AuthorPair` / `VerifyOptions` / `ProgressEvent`）。
进度经 `window.__refcheck_progress(event)` 回调推送，含熔断数据源列表供前端弹 Toast。

## 判定规则

- 已验证：题名分 ≥ 0.93 且作者/年份无硬性冲突
- 部分匹配：题名分 0.80~0.93，或题名达标但作者/年份硬冲突
- 未找到：题名分 < 0.80，不生成修正版
- 年份相差 1 年标注「可能为在线优先出版与正式刊期之差」，不算硬冲突

## 运行测试

```bash
python -m venv .venv && .venv/bin/pip install pytest
.venv/bin/pytest -q
```

## 进度

- 第 1 步（已完成）：目录结构、API 契约、解析器、评分引擎、单元测试（17 项全过）
- 第 2 步（已完成）：五大数据库客户端、并发控制、熔断器、SQLite 缓存、两轮漏斗，pytest 累计 30 项全过
- 第 3 步（已完成）：React + Tailwind 前端（深色模式、Diff 抽屉、拖拽导入、熔断 Toast）、PyWebView 入口与 `--cli` 模式、CI（tsc / ESLint / pytest）

## 运行

```bash
# 前端构建
cd frontend && npm ci && npm run build && cd ..
# 桌面窗口
pip install pywebview && python backend/app.py
# 命令行批量核查
python backend/app.py --cli refs.txt --out result.csv
```

Windows 用户直接下载 Release 中的 `RefCheck.exe` 双击运行（免安装），
也支持 `RefCheck.exe --cli refs.txt --out result.csv`。
