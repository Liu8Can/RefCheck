架构换代：Next.js 15（App Router）+ TypeScript + Tailwind CSS v4 + shadcn/ui 全栈重构，告别 PyWebView 封装。

- 核查引擎全量移植为 TypeScript（src/lib/engine/，零第三方依赖），逻辑与 v3.1 等价：GB/T 7714 / APA / BibTeX / RIS 解析、逐字段评分、五数据源两轮漏斗、429 指数退避不计熔断、QPS 限流、零候选串行救援补查
- 「异常/重试」状态与「未找到」严格区分，请求失败绝不伪装成文献不存在；未找到不生成修正版
- 服务端 Route Handlers + SSE 实时诊断日志（解析字段 / API 状态码 / 打分判定）
- Bento 统计看板点击过滤、置信度条与来源徽章、Diff 抽屉一键复制修正版、深色模式
- 运行：npm install && npm run dev；生产：npm run build && npm run start（standalone）
