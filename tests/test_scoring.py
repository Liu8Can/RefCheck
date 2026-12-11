"""评分引擎测试：三档判定、防幻觉红线、刊名缩写、作者配对、去重、撤稿。"""
from refcheck.engine import build_corrected, mark_duplicates, score_candidate, verdict
from refcheck.engine.scoring import author_surname, journal_similarity, similarity
from refcheck.models import Candidate, CheckResult, ParsedReference
from refcheck.parsers import parse_reference

REAL = parse_reference(
    "Bray F, Laversanne M, Sung H, et al. Global cancer statistics 2022: "
    "GLOBOCAN estimates of incidence and mortality worldwide for 36 cancers "
    "in 185 countries[J]. CA Cancer J Clin, 2024, 74(3): 229-263."
)
REAL_CAND = Candidate(
    title=(
        "Global cancer statistics 2022: GLOBOCAN estimates of incidence and "
        "mortality worldwide for 36 cancers in 185 countries"
    ),
    authors=["Freddie Bray", "Mathieu Laversanne", "Hyuna Sung"],
    journal="CA: A Cancer Journal for Clinicians",
    year=2024,
    volume="74",
    issue="3",
    pages="229-263",
    doi="10.3322/caac.21834",
    source="crossref",
)


def test_real_reference_verified():
    confidence, scores, pairs, mismatches = score_candidate(REAL, REAL_CAND)
    assert scores.title == 1.0
    assert scores.author == 1.0
    assert all(p.matched_author for p in pairs)
    assert verdict(REAL, REAL_CAND, scores) == "verified"
    corrected = build_corrected(REAL, REAL_CAND, "verified")
    assert "10.3322/caac.21834" in corrected
    assert "[J]" in corrected


def test_fabricated_reference_not_found_and_no_corrected():
    """虚假编造文献：题名分 < 0.80 判未找到，且严禁生成修正版。"""
    fake = parse_reference(
        "Smith J, Doe A. Quantum entanglement therapy reverses aging in "
        "humans: a randomized trial[J]. Nature, 2025, 999(1): 1-10."
    )
    cand = Candidate(
        title="Quantum entanglement and information processing",
        authors=["Someone Else"],
        journal="Nature",
        year=2020,
        doi="10.1038/example",
        source="crossref",
    )
    _, scores, _, _ = score_candidate(fake, cand)
    status = verdict(fake, cand, scores)
    assert scores.title < 0.80
    assert status == "not_found"
    assert build_corrected(fake, cand, status) == ""


def test_partial_when_title_close_but_not_exact():
    ref = parse_reference(
        "Bray F. Global cancer statistics 2022 estimates of incidence[J]. "
        "CA Cancer J Clin, 2024, 74(3): 229-263."
    )
    cand = Candidate(
        title="Global cancer statistics 2022: GLOBOCAN estimates of incidence "
        "and mortality worldwide",
        authors=["Freddie Bray"],
        journal="CA Cancer J Clin",
        year=2024,
    )
    _, scores, _, _ = score_candidate(ref, cand)
    assert verdict(ref, cand, scores) in ("partial", "verified")
    assert scores.title >= 0.80


def test_year_off_by_one_annotated_not_hard_conflict():
    cand = Candidate(
        title=REAL_CAND.title,
        authors=REAL_CAND.authors,
        journal=REAL_CAND.journal,
        year=2023,  # 在线优先 2023 / 正式刊期 2024
    )
    _, scores, _, mismatches = score_candidate(REAL, cand)
    assert scores.year == 0.7
    assert any("在线优先" in m for m in mismatches)
    assert verdict(REAL, cand, scores) == "verified"


def test_author_hard_conflict_downgrades_to_partial():
    cand = Candidate(
        title=REAL_CAND.title,
        authors=["Totally Different", "Another Person"],
        journal=REAL_CAND.journal,
        year=2024,
    )
    _, scores, _, mismatches = score_candidate(REAL, cand)
    assert scores.title == 1.0
    assert verdict(REAL, cand, scores) == "partial"
    assert any("首作者" in m for m in mismatches)


def test_journal_abbreviation_matching():
    assert journal_similarity(
        "N Engl J Med", "New England Journal of Medicine"
    ) >= 0.9
    assert journal_similarity(
        "Signal Transduct Target Ther",
        "Signal Transduction and Targeted Therapy",
    ) >= 0.9
    assert journal_similarity("Lancet Oncol", "The Lancet Oncology") >= 0.85


def test_title_html_tags_stripped():
    assert similarity("Role of <i>SARI</i> in cancer", "Role of SARI in cancer") == 1.0


def test_author_surname_forms():
    assert author_surname("Bray F") == "Bray"
    assert author_surname("F Bray") == "Bray"
    assert author_surname("Bray, Freddie") == "Bray"
    assert author_surname("Freddie Bray") == "Bray"
    assert author_surname("Jiang YZ") == "Jiang"
    assert author_surname("GBD 2019 Collaborators") == ""  # 团体作者不比对


def test_retracted_flag_in_mismatches():
    cand = Candidate(
        title=REAL_CAND.title,
        authors=REAL_CAND.authors,
        journal=REAL_CAND.journal,
        year=2024,
        retracted=True,
    )
    _, _, _, mismatches = score_candidate(REAL, cand)
    assert any("撤稿" in m for m in mismatches)


def test_mark_duplicates_by_doi_and_title():
    def make(i, doi, title):
        return CheckResult(
            index=i,
            raw="",
            parsed=ParsedReference(raw="", title=title),
            doi=doi,
            found_title=title,
        )

    results = [
        make(0, "10.1/a", "Paper One"),
        make(1, "10.1/a", "Paper One (duplicate entry)"),
        make(2, "10.1/b", "Paper Two"),
        make(3, "", "Paper Two"),
    ]
    mark_duplicates(results)
    assert results[0].duplicate_of is None
    assert results[1].duplicate_of == 0
    assert results[2].duplicate_of is None
    assert results[3].duplicate_of == 2


def test_format_authors_pubmed_style():
    from refcheck.engine.scoring import format_authors_gbt

    assert format_authors_gbt(["Bray F", "Laversanne M"]) == "Bray F, Laversanne M"
    assert format_authors_gbt(["Freddie Bray"]) == "Bray F"
    assert format_authors_gbt(["Bray, Freddie"]) == "Bray F"
