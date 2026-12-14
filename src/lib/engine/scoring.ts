/**
 * 逐字段量化评分与三档判定引擎（与 Python 版 engine/scoring.py 等价）。
 *
 * 判定阈值（防幻觉红线）：
 * - 已验证 verified：题名分 >= 0.93 且作者/年份无硬性冲突
 * - 部分匹配 partial：题名分 0.80 ~ 0.93，或题名达标但作者/年份硬冲突
 * - 未找到 not_found：题名分 < 0.80 —— 严禁生成修正版
 */
import { cleanTitle } from "./parsers";
import type {
  AuthorPair,
  Candidate,
  CheckResult,
  FieldScores,
  ParsedReference,
  Status,
} from "./types";

export const VERIFIED_TITLE_THRESHOLD = 0.93;
export const PARTIAL_TITLE_THRESHOLD = 0.8;

/** 常见期刊缩写 → 全称（刊名分计算前先归一） */
export const JOURNAL_ABBREVIATIONS: Record<string, string> = {
  "n engl j med": "new england journal of medicine",
  nejm: "new england journal of medicine",
  "lancet oncol": "lancet oncology",
  "jama oncol": "jama oncology",
  "nat commun": "nature communications",
  "nat med": "nature medicine",
  "nat rev cancer": "nature reviews cancer",
  "cancer cell": "cancer cell",
  "signal transduct target ther": "signal transduction and targeted therapy",
  "mol cancer": "molecular cancer",
  "proc natl acad sci usa": "proceedings of the national academy of sciences",
  pnas: "proceedings of the national academy of sciences",
  "br j cancer": "british journal of cancer",
  "eur j cancer": "european journal of cancer",
  "ann oncol": "annals of oncology",
  "j clin oncol": "journal of clinical oncology",
  "clin cancer res": "clinical cancer research",
  "int j cancer": "international journal of cancer",
  "am j med": "american journal of medicine",
  bmj: "bmj",
  jama: "jama",
};

export function normalize(s: string): string {
  const decomposed = cleanTitle(s).normalize("NFKD");
  const stripped = decomposed.replace(/\p{M}/gu, "");
  return stripped
    .toLowerCase()
    .replace(/[^0-9a-z\u4e00-\u9fff]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function round4(n: number): number {
  return Math.round(n * 10000) / 10000;
}

/**
 * difflib.SequenceMatcher.ratio() 的等价实现（Gestalt 模式匹配）。
 * 含 autojunk：b 长度 > 200 时剔除出现率 > 1% 的热门字符。
 */
export function sequenceRatio(a: string, b: string): number {
  const total = a.length + b.length;
  if (total === 0) return 1;
  const matches = matchingBlocksTotal(a, b);
  return (2 * matches) / total;
}

function matchingBlocksTotal(a: string, b: string): number {
  // b2j 索引
  const b2j = new Map<string, number[]>();
  for (let i = 0; i < b.length; i++) {
    const list = b2j.get(b[i]);
    if (list) list.push(i);
    else b2j.set(b[i], [i]);
  }
  // autojunk
  if (b.length > 200) {
    const popular = new Set<string>();
    const ntest = Math.floor(b.length / 100) + 1;
    for (const [ch, idxs] of b2j) {
      if (idxs.length > ntest) popular.add(ch);
    }
    for (const ch of popular) b2j.delete(ch);
  }

  let total = 0;
  const queue: Array<[number, number, number, number]> = [
    [0, a.length, 0, b.length],
  ];
  while (queue.length > 0) {
    const [alo, ahi, blo, bhi] = queue.pop()!;
    const [i, j, k] = longestMatch(a, b2j, alo, ahi, blo, bhi);
    if (k > 0) {
      total += k;
      if (alo < i && blo < j) queue.push([alo, i, blo, j]);
      if (i + k < ahi && j + k < bhi) queue.push([i + k, ahi, j + k, bhi]);
    }
  }
  return total;
}

function longestMatch(
  a: string,
  b2j: Map<string, number[]>,
  alo: number,
  ahi: number,
  blo: number,
  bhi: number,
): [number, number, number] {
  let bestI = alo;
  let bestJ = blo;
  let bestSize = 0;
  let j2len = new Map<number, number>();
  for (let i = alo; i < ahi; i++) {
    const newJ2len = new Map<number, number>();
    for (const j of b2j.get(a[i]) ?? []) {
      if (j < blo) continue;
      if (j >= bhi) break;
      const k = (j2len.get(j - 1) ?? 0) + 1;
      newJ2len.set(j, k);
      if (k > bestSize) {
        bestI = i - k + 1;
        bestJ = j - k + 1;
        bestSize = k;
      }
    }
    j2len = newJ2len;
  }
  return [bestI, bestJ, bestSize];
}

/** 编辑距离（SequenceMatcher）+ 词集合 Jaccard 的加权相似度。 */
export function similarity(a: string, b: string): number {
  const na = normalize(a);
  const nb = normalize(b);
  if (!na || !nb) return 0;
  if (na === nb) return 1;
  const ratio = sequenceRatio(na, nb);
  const ta = new Set(na.split(" "));
  const tb = new Set(nb.split(" "));
  const inter = [...ta].filter((t) => tb.has(t)).length;
  const union = new Set([...ta, ...tb]).size;
  const jaccard = ta.size && tb.size ? inter / union : 0;
  let score = 0.55 * ratio + 0.45 * jaccard;
  if (na.includes(nb) || nb.includes(na)) score = Math.max(score, 0.95);
  // 题名被截断引用（词集合近乎子集）是强证据，如只引主标题不引副标题
  const [smaller, larger] = ta.size <= tb.size ? [ta, tb] : [tb, ta];
  if (smaller.size >= 4) {
    const containment =
      [...smaller].filter((t) => larger.has(t)).length / smaller.size;
    if (containment >= 0.9) {
      score = Math.max(
        score,
        0.85 + 0.1 * containment * Math.sqrt(smaller.size / larger.size),
      );
    }
  }
  return round4(score);
}

function expandJournal(name: string): string {
  return JOURNAL_ABBREVIATIONS[normalize(name)] ?? name;
}

/** 刊名相似度，兼容缩写刊名与全称（映射表 + 词级子序列匹配）。 */
export function journalSimilarity(a: string, b: string): number {
  const ea = expandJournal(a);
  const eb = expandJournal(b);
  const sim = similarity(ea, eb);
  if (sim >= 0.85) return sim;
  const ta = normalize(ea).split(" ").filter(Boolean);
  const tb = normalize(eb).split(" ").filter(Boolean);
  if (ta.length === 0 || tb.length === 0) return sim;
  const [short, long] = ta.length <= tb.length ? [ta, tb] : [tb, ta];

  const isSubseq = (x: string, y: string): boolean => {
    let idx = 0;
    for (const c of y) {
      if (c === x[idx]) idx++;
      if (idx === x.length) return true;
    }
    return idx === x.length;
  };
  const tokenMatch = (x: string, y: string): boolean =>
    x === y ||
    y.startsWith(x) ||
    x.startsWith(y) ||
    (x.length === 1 && y.startsWith(x)) ||
    (x.length >= 3 && isSubseq(x, y));

  const meaningful = short.filter((x) => x.length > 1);
  if (
    meaningful.length > 0 &&
    meaningful.every((x) => long.some((y) => tokenMatch(x, y)))
  ) {
    return Math.max(sim, 0.9);
  }
  return sim;
}

/** 从各种作者写法里提取姓；团体作者返回空（不参与比对、不扣分）。 */
export function authorSurname(author: string): string {
  const first = (author || "")
    .trim()
    .replace(/\bet al\.?$/i, "")
    .trim();
  if (!first) return "";
  if (/[\u4e00-\u9fff]/.test(first)) return first.replace(/\s+/g, "");
  if (/\b(group|consortium|committee|collaborators|investigators)\b/i.test(first)) {
    return "";
  }
  if (first.includes(",")) return first.split(",")[0].trim(); // "Bray, Freddie"
  const parts = first.split(/\s+/);
  if (parts.length === 1) return parts[0];

  const isInitials = (w: string): boolean => {
    const t = w.replace(/^\.+|\.+$/g, "");
    return /^([A-Z]\.?){1,3}$/.test(t) || t.length === 1;
  };
  const nameParts = parts.filter((w) => !isInitials(w));
  if (nameParts.length === 1) return nameParts[0]; // "Bray F" / "F Bray" / "Jiang YZ"
  if (nameParts.length === 0) return parts[0];
  return nameParts[nameParts.length - 1]; // 全名形式 "Freddie Bray"：姓在最后
}

/** 作者逐个配对分。原文带 et al 时只核列出的作者。 */
export function authorFieldScore(
  ref: ParsedReference,
  cand: Candidate,
): { score: number; pairs: AuthorPair[] } {
  if (ref.authors.length === 0 || cand.authors.length === 0) {
    return { score: 0, pairs: [] };
  }
  const candSurnames = cand.authors.map(authorSurname);
  const pairs: AuthorPair[] = [];
  let matched = 0;
  for (const a of ref.authors) {
    const surname = authorSurname(a);
    if (!surname) {
      matched += 1;
      pairs.push({
        input_author: a,
        matched_author: "",
        note: "团体作者，不比对",
      });
      continue;
    }
    let hit = "";
    for (let i = 0; i < cand.authors.length; i++) {
      if (
        candSurnames[i] &&
        normalize(surname) === normalize(candSurnames[i])
      ) {
        hit = cand.authors[i];
        break;
      }
    }
    if (hit) matched += 1;
    pairs.push({ input_author: a, matched_author: hit, note: "" });
  }
  return { score: round4(matched / ref.authors.length), pairs };
}

export function yearFieldScore(
  ref: ParsedReference,
  cand: Candidate,
): number {
  if (!ref.year || !cand.year) return 0;
  if (ref.year === cand.year) return 1;
  if (Math.abs(ref.year - cand.year) === 1) return 0.7;
  return 0;
}

export interface ScoredCandidate {
  confidence: number;
  scores: FieldScores;
  author_pairs: AuthorPair[];
  mismatches: string[];
}

/** 返回 (综合置信度, 逐字段分, 作者配对, 大白话差异说明)。 */
export function scoreCandidate(
  ref: ParsedReference,
  cand: Candidate,
): ScoredCandidate {
  const titleSim = similarity(ref.title, cand.title);
  const { score: authorScore, pairs } = authorFieldScore(ref, cand);
  const venueScore =
    ref.journal && cand.journal
      ? journalSimilarity(ref.journal, cand.journal)
      : 0;
  const scores: FieldScores = {
    title: titleSim,
    author: authorScore,
    venue: venueScore,
    year: yearFieldScore(ref, cand),
  };

  const mismatches: string[] = [];
  let confidence = titleSim * 0.75;
  if (ref.year && cand.year) {
    if (ref.year === cand.year) {
      confidence += 0.1;
    } else if (Math.abs(ref.year - cand.year) === 1) {
      confidence += 0.07;
      mismatches.push(
        `年份相差 1 年：原文 ${ref.year} / 库中 ${cand.year}` +
          "（可能为在线优先出版与正式刊期之差）",
      );
    } else {
      mismatches.push(`年份不一致：原文 ${ref.year} / 库中 ${cand.year}`);
    }
  } else if (cand.year) {
    confidence += 0.05;
  }

  const surname = ref.authors.length > 0 ? authorSurname(ref.authors[0]) : "";
  if (surname && cand.authors.length > 0) {
    if (
      cand.authors.some(
        (a) => normalize(surname) === normalize(authorSurname(a)),
      )
    ) {
      confidence += 0.1;
    } else {
      mismatches.push(
        `首作者不一致：原文 ${surname} / 库中 ${cand.authors.slice(0, 3).join(", ")}`,
      );
    }
  } else if (cand.authors.length > 0) {
    confidence += 0.05;
  }

  if (ref.journal && cand.journal) {
    confidence += 0.05 * venueScore;
    if (venueScore < 0.5) {
      mismatches.push(`刊名不一致：原文 ${ref.journal} / 库中 ${cand.journal}`);
    }
  } else if (cand.journal) {
    confidence += 0.025;
  }

  if (ref.doi && cand.doi && ref.doi.toLowerCase() === cand.doi.toLowerCase()) {
    confidence = Math.max(confidence, 0.99);
  }
  if (cand.retracted) {
    mismatches.push("警告：该文献在 Crossref 中有撤稿（retraction）标记");
  }

  return {
    confidence: round4(Math.min(confidence, 1)),
    scores,
    author_pairs: pairs,
    mismatches,
  };
}

/** 三档判定。题名达标但作者/年份硬冲突时降为部分匹配。 */
export function verdict(
  ref: ParsedReference,
  cand: Candidate,
  scores: FieldScores,
): Status {
  if (scores.title < PARTIAL_TITLE_THRESHOLD) return "not_found";
  if (scores.title < VERIFIED_TITLE_THRESHOLD) return "partial";
  const surname = ref.authors.length > 0 ? authorSurname(ref.authors[0]) : "";
  const authorConflict = Boolean(
    surname &&
      cand.authors.length > 0 &&
      !cand.authors.some(
        (a) => normalize(surname) === normalize(authorSurname(a)),
      ),
  );
  const yearConflict = Boolean(
    ref.year && cand.year && Math.abs(ref.year - cand.year) > 1,
  );
  if (authorConflict || yearConflict) return "partial";
  return "verified";
}

export function formatAuthorsGbt(authors: string[]): string {
  const names: string[] = [];
  for (const raw of authors) {
    const a = (raw || "").trim();
    if (!a) continue;
    if (/[\u4e00-\u9fff]/.test(a)) {
      names.push(a.replace(/\s+/g, ""));
    } else if (a.includes(",")) {
      // "Bray, Freddie" -> "Bray F"
      const comma = a.indexOf(",");
      const surname = a.slice(0, comma).trim();
      const given = a.slice(comma + 1).trim();
      const initials = given
        .split(/[\s\-]+/)
        .filter(Boolean)
        .map((w) => w[0].toUpperCase())
        .join("");
      names.push(initials ? `${surname} ${initials}` : surname);
    } else {
      const parts = a.split(/\s+/);
      if (parts.length === 1) {
        names.push(parts[0]);
      } else if (
        /^([A-Z]\.?){1,3}$/.test(parts[parts.length - 1].replace(/^\.+|\.+$/g, "")) &&
        parts[parts.length - 1].length <= 3
      ) {
        // PubMed 形式 "Bray F"：姓在前、缩写在后，原样保留
        names.push(
          `${parts[0]} ${parts[parts.length - 1].replace(/^\.+|\.+$/g, "")}`,
        );
      } else {
        const initials = parts
          .slice(0, -1)
          .filter(Boolean)
          .map((p) => p[0].toUpperCase())
          .join("");
        names.push(`${parts[parts.length - 1]} ${initials}`);
      }
    }
  }
  if (names.length > 3) return names.slice(0, 3).join(", ") + ", et al";
  return names.join(", ");
}

/** 生成 GB/T 7714 修正版。not_found 时恒返回空字符串（红线）。 */
export function buildCorrected(
  ref: ParsedReference,
  cand: Candidate,
  status: Status,
): string {
  if (status === "not_found") return "";
  const authors = formatAuthorsGbt(cand.authors) || ref.authors.join(", ");
  const docType = ref.doc_type || "J";
  let out = `${authors}. ${cleanTitle(cand.title)}[${docType}].`;
  const journal = cand.journal || ref.journal;
  const year = cand.year || ref.year;
  const volume = cand.volume || ref.volume;
  const issue = cand.issue || ref.issue;
  const pages = cand.pages || ref.pages;
  let tail = journal;
  if (year) tail += `, ${year}`;
  if (volume) {
    tail += `, ${volume}`;
    if (issue) tail += `(${issue})`;
  }
  if (pages) tail += `: ${pages}`;
  if (tail) out += ` ${tail}.`;
  if (cand.doi) out += ` DOI:${cand.doi}.`;
  return out;
}

/** 同 DOI 或同规范化题名标为重复，指向首次出现的条目序号。 */
export function markDuplicates(results: CheckResult[]): void {
  const seenDoi = new Map<string, number>();
  const seenTitle = new Map<string, number>();
  for (const r of results) {
    const doiKey = r.doi ? r.doi.toLowerCase() : "";
    const titleKey = normalize(r.found_title || r.parsed.title);
    if (doiKey && seenDoi.has(doiKey)) {
      r.duplicate_of = seenDoi.get(doiKey)!;
    } else if (titleKey && seenTitle.has(titleKey)) {
      r.duplicate_of = seenTitle.get(titleKey)!;
    }
    if (doiKey && !seenDoi.has(doiKey)) seenDoi.set(doiKey, r.index);
    if (titleKey && !seenTitle.has(titleKey)) seenTitle.set(titleKey, r.index);
  }
}
