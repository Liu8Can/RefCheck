# 引真 RefCheck

参考文献核查工具：粘贴即查真伪与字段错误，给 DOI 和 GB/T 7714 修正版。
解决 AI 生成参考文献的「引用幻觉」与格式错乱。

## 技术架构

- **Next.js 15（App Router）+ TypeScript + Tailwind CSS v4 + shadcn/ui + Lucide**
- 核查引擎纯 TypeScript（`src/lib/engine/`，零第三方依赖）：解析、逐字段评分、
  五数据源两轮漏斗检索、限流退避、熔断、串行救援补查、导出
- 服务端 Route Handlers：`/api/parse`、`/api/verify`（SSE 实时日志与进度）、`/api/export`
- 直连公开学术数据库：Crossref、OpenAlex、Europe PMC、Semantic Scholar、PubMed
- 无账号、无遥测；判定为「未找到」的条目不生成修正版（防二次幻觉）；
  限流/超时等请求失败标记为「异常/重试」，绝不伪装成未找到

## 运行

```bash
npm install
npm run dev     # 开发 http://localhost:3000
npm run build && npm run start   # 生产（standalone 输出）
```

## 判定规则

| 状态 | 条件 |
|---|---|
| 已验证 | 题名分 ≥ 0.93 且作者/年份无硬冲突 |
| 部分匹配 | 题名分 0.80 ~ 0.93 |
| 未找到 | 题名分 < 0.80 或各库均无候选 |
| 异常/重试 | 限流、超时、熔断等请求失败 |

支持 GB/T 7714、APA、BibTeX、RIS 输入；导出 CSV、GB/T 7714 修正版、BibTeX、JSON。
中文期刊在国际数据库覆盖有限，查不到不等于不存在，请结合知网/万方人工确认。

MIT License
