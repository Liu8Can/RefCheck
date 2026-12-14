/**
 * 冒烟脚本：2 条真文献 + 1 条编造文献，验证解析/核查/导出全链路。
 *
 * 运行方式（任一）：
 *   npx tsx scripts/smoke.mjs
 *   npx tsc src/lib/engine/*.ts --outDir scripts/dist-engine \
 *     --module nodenext --target es2022 --moduleResolution nodenext
 *   node scripts/smoke.mjs
 */
let engine;
try {
  engine = await import("../src/lib/engine/index.ts");
} catch {
  try {
    engine = await import("./dist-engine/index.js");
  } catch {
    console.error(
      "无法加载引擎：请用 `npx tsx scripts/smoke.mjs` 运行，" +
        "或先按文件头注释编译到 scripts/dist-engine 再运行。",
    );
    process.exit(2);
  }
}

const { parseReferences, verifyBatch, exportResults } = engine;

const text = `
[1] Bray F, Laversanne M, Sung H, et al. Global cancer statistics 2022: GLOBOCAN estimates of incidence and mortality worldwide for 36 cancers in 185 countries[J]. CA Cancer J Clin, 2024, 74(3): 229-263.
[2] Schmid P, Cortes J, Pusztai L, et al. Pembrolizumab for Early Triple-Negative Breast Cancer[J]. N Engl J Med, 2020, 382(9): 810-821.
[3] Zhang W, Li N, Wang Q, et al. Quantum entanglement therapy reverses aging in triple-negative breast cancer patients[J]. Nature Medicine, 2024, 30(5): 1234-1245.
`;

const refs = parseReferences(text);
console.log(`解析出 ${refs.length} 条：`);
for (const r of refs) {
  console.log(
    `  题名=${r.title} | 作者=${r.authors.join(",")} | 刊名=${r.journal} | 年份=${r.year}`,
  );
}

const results = await verifyBatch(
  refs,
  { concurrency: 4 },
  (line) => console.log(line),
  (event) => {
    if (event.log) console.log(`  进度 ${event.done}/${event.total} ${event.log}`);
  },
);

console.log("\n核查结果：");
for (const r of results) {
  console.log(
    `  #${r.index + 1} ${r.status} 置信度=${r.confidence} 题名分=${r.scores.title} ` +
      `来源=${r.source || "-"} DOI=${r.doi || "-"}`,
  );
  if (r.corrected_reference) console.log(`      修正版：${r.corrected_reference}`);
  if (r.error) console.log(`      异常原因：${r.error}`);
}

console.log("\nGB/T 修正版导出：");
console.log(exportResults(results, "gbt7714") || "（空）");

const ok =
  results.length === 3 &&
  results[0].status === "verified" &&
  results[1].status === "verified" &&
  results[2].status !== "verified" &&
  results[2].corrected_reference === "";
console.log(ok ? "冒烟通过 ✅" : "冒烟未达预期 ⚠️（检查网络/限流日志）");
process.exit(ok ? 0 : 1);
