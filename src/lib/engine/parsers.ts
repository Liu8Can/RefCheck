/**
 * 多格式脏数据解析器：GB/T 7714 / APA / BibTeX / RIS。
 * 与 Python 版 parsers/reference.py 逻辑等价（docx 读取不在此列，
 * Next.js 侧由上传层提取文本后传入 parseReferences）。
 *
 * 设计原则：解析失败也要尽量给出题名（兜底取最长句段），
 * 因为题名是后续多库检索的主键；解析不出的条目由引擎标 error，
 * 绝不编造字段。
 */
import { makeParsedReference, type ParsedReference } from "./types";

/** 剥离 Crossref 题名里混入的 <i> 等 HTML 标签。 */
export function cleanTitle(s: string): string {
  return (s || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
}

export const DOI_RE = /10\.\d{4,9}\/[^\s,;，；\]\)）]+/;
export const YEAR_RE = /(?:19|20)\d{2}/;
const NUMBERING_RE = /^(\[\d+\]|\d+[\.\)、])\s*/;

export function splitAuthors(text: string): string[] {
  return (text || "")
    .split(/[,，;；、]|\band\b|&/)
    .map((p) => p.trim())
    .filter((p) => p && !/et al/i.test(p));
}

/** 解析单条参考文献文本（GB/T 7714 优先，其次 APA，最后兜底）。 */
export function parseReference(raw: string): ParsedReference {
  let text = raw.replace(/\s+/g, " ").trim();
  text = text.replace(NUMBERING_RE, "");
  const ref = makeParsedReference({ raw: raw.trim() });

  const doiMatch = text.match(DOI_RE);
  if (doiMatch) ref.doi = doiMatch[0].replace(/[.。]+$/, "");

  // GB/T 7714：作者. 题名[文献类型]. 刊名, 年, 卷(期): 页码.
  let m = text.match(
    /^(?<authors>.+?)[\.。]\s*(?<title>.+?)\[(?<type>[A-Za-z/]+)\][\.。]?\s*(?<rest>.*)$/,
  );
  if (m?.groups) {
    ref.authors = splitAuthors(m.groups.authors);
    ref.title = m.groups.title.trim().replace(/[.。]+$/, "");
    ref.doc_type = m.groups.type.toUpperCase();
    const jm = m.groups.rest.match(
      /^(?<journal>.+?)[,，]\s*(?<year>(?:19|20)\d{2})(?:[,，]\s*(?<vol>\d+)(?:\((?<issue>[^)]+)\))?)?(?:\s*[:：]\s*(?<pages>[0-9A-Za-z\.\-–—]+))?/,
    );
    if (jm?.groups) {
      ref.journal = jm.groups.journal.trim();
      ref.year = parseInt(jm.groups.year, 10);
      ref.volume = jm.groups.vol || "";
      ref.issue = jm.groups.issue || "";
      ref.pages = (jm.groups.pages || "").replace(/[.。]+$/, "");
    }
    return finish(ref);
  }

  // APA：作者 (年). 题名. 刊名, 卷(期), 页码.
  m = text.match(
    /^(?<authors>.+?)\s*\((?<year>(?:19|20)\d{2})[a-z]?\)[\.。]\s*(?<title>.+?)[\.。]\s*(?<rest>.*)$/,
  );
  if (m?.groups) {
    ref.authors = splitAuthors(m.groups.authors);
    ref.year = parseInt(m.groups.year, 10);
    ref.title = m.groups.title.trim();
    const jm = m.groups.rest.match(
      /^(?<journal>.+?)[,，]\s*(?<vol>\d+)(?:\((?<issue>[^)]+)\))?(?:[,，]\s*(?<pages>[0-9\-–—]+))?/,
    );
    if (jm?.groups) {
      ref.journal = jm.groups.journal.trim();
      ref.volume = jm.groups.vol;
      ref.issue = jm.groups.issue || "";
      ref.pages = jm.groups.pages || "";
    }
    return finish(ref);
  }

  // 兜底：按句号切分取最长一段当题名，年份取最后一个出现的
  const parts = text
    .split(/[\.。]\s+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length > 0) {
    ref.title = parts
      .reduce((a, b) => (b.length > a.length ? b : a))
      .replace(/[.。]+$/, "");
    if (parts[0] !== ref.title) ref.authors = splitAuthors(parts[0]);
  }
  const years = text.match(/(?:19|20)\d{2}/g);
  if (years) ref.year = parseInt(years[years.length - 1], 10);
  return finish(ref);
}

function finish(ref: ParsedReference): ParsedReference {
  return makeParsedReference(ref);
}

/**
 * 把粘贴/导入的整段文本切成一条条参考文献并解析。
 * 兼容：BibTeX、RIS、编号列表（含换行折断续行）、空行分段、逐行列表。
 */
export function parseReferences(text: string): ParsedReference[] {
  if (/@\w+\s*\{/.test(text)) {
    const refs = parseBibtex(text);
    if (refs.length > 0) return refs;
  }
  if (/^TY  - /m.test(text)) {
    const refs = parseRis(text);
    if (refs.length > 0) return refs;
  }

  const normalized = text.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  const lines = normalized.split("\n").map((ln) => ln.trim());
  const numbered = lines.filter((ln) => NUMBERING_RE.test(ln));
  let raws: string[] = [];
  if (numbered.length >= 2) {
    let current = "";
    for (const ln of lines) {
      if (!ln) continue;
      if (NUMBERING_RE.test(ln)) {
        if (current) raws.push(current);
        current = ln;
      } else {
        // 续行：换行折断的同一条
        current = current ? `${current} ${ln}` : ln;
      }
    }
    if (current) raws.push(current);
  } else {
    const blocks = normalized
      .split(/\n\s*\n/)
      .map((b) => b.trim())
      .filter(Boolean);
    if (blocks.length >= 2 && blocks.every((b) => b.length > 30)) {
      raws = blocks.map((b) => b.replace(/\s*\n\s*/g, " "));
    } else {
      raws = lines.filter((ln) => ln.length > 15);
    }
  }
  return raws.map(parseReference);
}

export function parseBibtex(text: string): ParsedReference[] {
  const refs: ParsedReference[] = [];
  for (const m of text.matchAll(/@(\w+)\s*\{[^,]+,(.*?)\n\}/gs)) {
    const body = m[2];
    const fields: Record<string, string> = {};
    for (const fm of body.matchAll(/(\w+)\s*=\s*[\{"](.*?)[\}"]\s*(?:[,\n]|$)/gs)) {
      fields[fm[1].toLowerCase()] = fm[2]
        .replace(/\s+/g, " ")
        .replace(/^[\s{}]+|[\s{}]+$/g, "");
    }
    if (!fields.title) continue;
    const year = fields.year || "";
    refs.push(
      makeParsedReference({
        raw: m[0].trim(),
        authors: (fields.author || "")
          .split(" and ")
          .map((a) => a.trim())
          .filter(Boolean),
        title: fields.title,
        journal: fields.journal || fields.booktitle || "",
        year: /^\d+$/.test(year) ? parseInt(year, 10) : null,
        volume: fields.volume || "",
        issue: fields.number || "",
        pages: (fields.pages || "").replace(/--/g, "-"),
        doi: fields.doi || "",
        doc_type: "J",
      }),
    );
  }
  return refs;
}

export function parseRis(text: string): ParsedReference[] {
  const refs: ParsedReference[] = [];
  let cur: Record<string, string | string[]> = {};
  let rawLines: string[] = [];

  const flush = () => {
    const ti = cur.TI;
    if (typeof ti === "string" && ti) {
      const year = String(cur.PY || "").slice(0, 4);
      refs.push(
        makeParsedReference({
          raw: rawLines.join("\n"),
          authors: Array.isArray(cur.AU) ? [...cur.AU] : [],
          title: ti,
          journal: typeof cur.JO === "string" ? cur.JO : "",
          year: /^\d+$/.test(year) ? parseInt(year, 10) : null,
          volume: typeof cur.VL === "string" ? cur.VL : "",
          issue: typeof cur.IS === "string" ? cur.IS : "",
          pages:
            (typeof cur.SP === "string" ? cur.SP : "") +
            (cur.EP ? `-${cur.EP}` : ""),
          doi: typeof cur.DO === "string" ? cur.DO : "",
          doc_type: "J",
        }),
      );
    }
  };

  for (const line of text.split(/\r\n|\r|\n/)) {
    const m = line.trim().match(/^([A-Z][A-Z0-9])  - (.*)$/);
    if (!m) continue;
    const tag = m[1];
    const val = m[2].trim();
    if (tag === "TY") {
      cur = {};
      rawLines = [line.trim()];
      continue;
    }
    rawLines.push(line.trim());
    if (tag === "ER") {
      flush();
      cur = {};
      rawLines = [];
    } else if (tag === "AU") {
      const au = cur.AU;
      if (Array.isArray(au)) au.push(val);
      else cur.AU = [val];
    } else {
      cur[tag] = val;
    }
  }
  flush();
  return refs;
}
