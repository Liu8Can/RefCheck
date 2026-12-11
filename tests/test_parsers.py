"""解析器测试：脏格式 GB/T 7714、折行、APA、BibTeX、RIS。"""
from refcheck.parsers import parse_reference, split_references

GBT = (
    "[1] Bray F, Laversanne M, Sung H, et al. Global cancer statistics 2022: "
    "GLOBOCAN estimates of incidence and mortality worldwide for 36 cancers "
    "in 185 countries[J]. CA Cancer J Clin, 2024, 74(3): 229-263."
)


def test_parse_gbt7714():
    ref = parse_reference(GBT)
    assert ref.authors == ["Bray F", "Laversanne M", "Sung H"]
    assert ref.title.startswith("Global cancer statistics 2022")
    assert ref.doc_type == "J"
    assert ref.journal == "CA Cancer J Clin"
    assert ref.year == 2024
    assert ref.volume == "74"
    assert ref.issue == "3"
    assert ref.pages == "229-263"
    assert ref.volume_issue_pages == "74(3): 229-263"


def test_parse_gbt_with_doi():
    ref = parse_reference(GBT + " DOI:10.3322/caac.21834.")
    assert ref.doi == "10.3322/caac.21834"


def test_split_numbered_with_wrapped_lines():
    text = (
        "[1] Jiang YZ, Ma D, Suo C, et al. Genomic and transcriptomic landscape\n"
        "of triple-negative breast cancers: subtypes and treatment strategies[J].\n"
        "Cancer Cell, 2019, 35(3): 428-440.\n"
        "[2] Sung H, Ferlay J, Siegel RL, et al. Global cancer statistics 2020[J].\n"
        "CA Cancer J Clin, 2021, 71(3): 209-249.\n"
    )
    refs = split_references(text)
    assert len(refs) == 2
    assert "landscape of triple-negative" in refs[0].title
    assert refs[0].journal == "Cancer Cell"
    assert refs[0].year == 2019
    assert refs[1].year == 2021


def test_parse_apa():
    ref = parse_reference(
        "Bray, F., Laversanne, M., & Sung, H. (2024). Global cancer "
        "statistics 2022. CA: A Cancer Journal for Clinicians, 74(3), 229-263."
    )
    assert ref.year == 2024
    assert ref.title == "Global cancer statistics 2022"
    assert ref.journal == "CA: A Cancer Journal for Clinicians"
    assert ref.volume == "74"


def test_parse_bibtex_last_field_without_trailing_comma():
    text = """@article{bray2024,
  author = {Bray, Freddie and Laversanne, Mathieu},
  title = {Global cancer statistics 2022},
  journal = {CA Cancer J Clin},
  year = {2024},
  volume = {74},
  number = {3},
  pages = {229--263},
  doi = {10.3322/caac.21834}
}
"""
    refs = split_references(text)
    assert len(refs) == 1
    assert refs[0].doi == "10.3322/caac.21834"
    assert refs[0].pages == "229-263"
    assert refs[0].authors[0] == "Bray, Freddie"


def test_parse_ris():
    text = """TY  - JOUR
AU  - Bray, Freddie
AU  - Laversanne, Mathieu
TI  - Global cancer statistics 2022
JO  - CA Cancer J Clin
PY  - 2024
VL  - 74
IS  - 3
SP  - 229
EP  - 263
DO  - 10.3322/caac.21834
ER  -
"""
    refs = split_references(text)
    assert len(refs) == 1
    assert refs[0].title == "Global cancer statistics 2022"
    assert refs[0].year == 2024
    assert refs[0].pages == "229-263"
    assert refs[0].doi == "10.3322/caac.21834"


def test_fallback_dirty_text_still_gets_title():
    ref = parse_reference(
        "Some Author. A very long and specific paper title about ferroptosis "
        "in cancer therapy. Some Journal 2023."
    )
    assert "ferroptosis" in ref.title
    assert ref.year == 2023
