/**
 * 五大公开学术数据库客户端。全部本机直连，无自有后端、无遥测。
 * 与 Python 版 clients/providers.py 等价。
 *
 * 每个 provider 签名统一：(ref, http) => Promise<Candidate[]>，
 * 有 DOI 时按 DOI 精确查，否则按题名检索取前 5 条候选。
 */
import { CONTACT_MAILTO, type HttpClient } from "./http";
import { cleanTitle, YEAR_RE } from "./parsers";
import {
  makeCandidate,
  type Candidate,
  type DatabaseId,
  type ParsedReference,
} from "./types";

export type Provider = (
  ref: ParsedReference,
  http: HttpClient,
) => Promise<Candidate[]>;

export const PROVIDER_LABELS: Record<DatabaseId, string> = {
  crossref: "Crossref",
  openalex: "OpenAlex",
  europepmc: "Europe PMC",
  semanticscholar: "Semantic Scholar",
  pubmed: "PubMed",
};

type Json = Record<string, any>;

function params(obj: Record<string, string | number>): string {
  return new URLSearchParams(
    Object.entries(obj).map(([k, v]) => [k, String(v)]),
  ).toString();
}

export async function searchCrossref(
  ref: ParsedReference,
  http: HttpClient,
): Promise<Candidate[]> {
  let items: Json[];
  if (ref.doi) {
    const data = await http.getJson<Json>(
      "https://api.crossref.org/works/" + encodeURIComponent(ref.doi),
      "crossref",
    );
    items = data?.message ? [data.message] : [];
  } else {
    const qs = params({
      "query.title": ref.title,
      mailto: CONTACT_MAILTO,
      rows: 5,
      select:
        "DOI,title,author,published,issued,container-title," +
        "volume,issue,page,URL,update-to",
    });
    const data = await http.getJson<Json>(
      `https://api.crossref.org/works?${qs}`,
      "crossref",
    );
    items = data?.message?.items ?? [];
  }
  return items.map((it) => {
    let year: number | null = null;
    for (const key of ["published", "issued"]) {
      const parts = it[key]?.["date-parts"] ?? [[null]];
      if (parts?.[0]?.[0]) {
        year = parts[0][0];
        break;
      }
    }
    const authors: string[] = [];
    for (const a of it.author ?? []) {
      const family = a.family ?? "";
      const given = a.given ?? "";
      if (family && given) authors.push(`${family}, ${given}`);
      else if (family || given) authors.push(family || given);
    }
    return makeCandidate({
      title: cleanTitle((it.title ?? [""])[0] ?? ""),
      authors,
      journal: (it["container-title"] ?? [""])[0] ?? "",
      year,
      volume: String(it.volume ?? ""),
      issue: String(it.issue ?? ""),
      pages: String(it.page ?? ""),
      doi: it.DOI ?? "",
      url: it.URL ?? "",
      source: "Crossref",
      retracted: (it["update-to"] ?? []).some((u: Json) =>
        ["retraction", "withdrawal"].includes(
          String(u.type ?? "").toLowerCase(),
        ),
      ),
    });
  });
}

export async function searchOpenalex(
  ref: ParsedReference,
  http: HttpClient,
): Promise<Candidate[]> {
  let items: Json[];
  if (ref.doi) {
    const url =
      "https://api.openalex.org/works/doi:" + encodeURIComponent(ref.doi);
    const data = await http.getJson<Json>(url, "openalex");
    items = data?.id ? [data] : [];
  } else {
    const qs = params({
      search: ref.title,
      mailto: CONTACT_MAILTO,
      "per-page": 5,
      select:
        "id,doi,title,authorships,publication_year," +
        "primary_location,biblio",
    });
    const data = await http.getJson<Json>(
      `https://api.openalex.org/works?${qs}`,
      "openalex",
    );
    items = data?.results ?? [];
  }
  return items.map((it) => {
    const loc = it.primary_location?.source ?? {};
    const biblio = it.biblio ?? {};
    let pages = "";
    if (biblio.first_page) {
      pages = String(biblio.first_page);
      if (biblio.last_page) pages += `-${biblio.last_page}`;
    }
    const doi = String(it.doi ?? "").replace("https://doi.org/", "");
    return makeCandidate({
      title: it.title ?? "",
      authors: (it.authorships ?? []).map(
        (a: Json) => a.author?.display_name ?? "",
      ),
      journal: loc.display_name ?? "",
      year: it.publication_year ?? null,
      volume: String(biblio.volume ?? ""),
      issue: String(biblio.issue ?? ""),
      pages,
      doi,
      url: doi ? `https://doi.org/${doi}` : (it.id ?? ""),
      source: "OpenAlex",
    });
  });
}

export async function searchEuropepmc(
  ref: ParsedReference,
  http: HttpClient,
): Promise<Candidate[]> {
  const query = async (q: string): Promise<Json[]> => {
    const qs = params({
      query: q,
      format: "json",
      pageSize: 5,
      resultType: "core",
    });
    const data = await http.getJson<Json>(
      `https://www.ebi.ac.uk/europepmc/webservices/rest/search?${qs}`,
      "europepmc",
    );
    return data?.resultList?.result ?? [];
  };

  let items = await query(
    ref.doi ? `DOI:"${ref.doi}"` : `TITLE:"${ref.title}"`,
  );
  if (items.length === 0 && !ref.doi) items = await query(ref.title);

  return items.map((it) => {
    const journal = it.journalInfo?.journal?.title ?? "";
    const authors = (it.authorList?.author ?? [])
      .map((a: Json) => a.fullName ?? "")
      .filter(Boolean);
    const doi = it.doi ?? "";
    return makeCandidate({
      title: String(it.title ?? "").replace(/\.+$/, ""),
      authors,
      journal,
      year: /^\d+$/.test(String(it.pubYear ?? ""))
        ? parseInt(String(it.pubYear), 10)
        : null,
      volume: String(it.journalInfo?.volume ?? ""),
      issue: String(it.journalInfo?.issue ?? ""),
      pages: String(it.pageInfo ?? ""),
      doi,
      url: doi ? `https://doi.org/${doi}` : "",
      source: "Europe PMC",
    });
  });
}

export async function searchSemanticscholar(
  ref: ParsedReference,
  http: HttpClient,
): Promise<Candidate[]> {
  const fields = "title,authors,year,venue,externalIds,url";
  let items: Json[];
  if (ref.doi) {
    const url =
      "https://api.semanticscholar.org/graph/v1/paper/DOI:" +
      encodeURIComponent(ref.doi) +
      `?fields=${fields}`;
    const data = await http.getJson<Json>(url, "semanticscholar");
    items = data?.title ? [data] : [];
  } else {
    const qs = params({ query: ref.title, limit: 5, fields });
    const data = await http.getJson<Json>(
      `https://api.semanticscholar.org/graph/v1/paper/search?${qs}`,
      "semanticscholar",
    );
    items = data?.data ?? [];
  }
  return items.map((it) => {
    const doi = it.externalIds?.DOI ?? "";
    return makeCandidate({
      title: it.title ?? "",
      authors: (it.authors ?? []).map((a: Json) => a.name ?? ""),
      journal: it.venue ?? "",
      year: it.year ?? null,
      doi,
      url: it.url ?? (doi ? `https://doi.org/${doi}` : ""),
      source: "Semantic Scholar",
    });
  });
}

export async function searchPubmed(
  ref: ParsedReference,
  http: HttpClient,
): Promise<Candidate[]> {
  const term = ref.doi ? `${ref.doi}[doi]` : `"${ref.title}"[Title]`;
  let qs = params({ db: "pubmed", term, retmode: "json", retmax: 5 });
  let data = await http.getJson<Json>(
    `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?${qs}`,
    "pubmed",
  );
  const ids: string[] = data?.esearchresult?.idlist ?? [];
  if (ids.length === 0) return [];
  qs = params({ db: "pubmed", id: ids.join(","), retmode: "json" });
  data = await http.getJson<Json>(
    `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?${qs}`,
    "pubmed",
  );
  const result = data?.result ?? {};
  const out: Candidate[] = [];
  for (const pid of ids) {
    const it = result[pid];
    if (!it) continue;
    let doi = "";
    for (const aid of it.articleids ?? []) {
      if (aid.idtype === "doi") doi = aid.value ?? "";
    }
    const yearMatch = String(it.pubdate ?? "").match(YEAR_RE);
    out.push(
      makeCandidate({
        title: String(it.title ?? "").replace(/\.+$/, ""),
        authors: (it.authors ?? []).map((a: Json) => a.name ?? ""),
        journal: it.fulljournalname || it.source || "",
        year: yearMatch ? parseInt(yearMatch[0], 10) : null,
        volume: String(it.volume ?? ""),
        issue: String(it.issue ?? ""),
        pages: String(it.pages ?? ""),
        doi,
        url: doi
          ? `https://doi.org/${doi}`
          : `https://pubmed.ncbi.nlm.nih.gov/${pid}/`,
        source: "PubMed",
      }),
    );
  }
  return out;
}

export const PROVIDERS: Record<DatabaseId, Provider> = {
  crossref: searchCrossref,
  openalex: searchOpenalex,
  europepmc: searchEuropepmc,
  semanticscholar: searchSemanticscholar,
  pubmed: searchPubmed,
};
