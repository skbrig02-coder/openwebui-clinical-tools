"""Offline unit tests for the PubMed clinical literature search tool.

These tests mock NCBI E-utilities HTTP. They do not need network access.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import sys
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pubmed_clinical_search
from pubmed_clinical_search import (
    Tools as PubMedTools,
    build_esearch_params,
    build_search_term,
    format_abstract,
    format_authors,
    parse_esearch_xml,
    parse_pubmed_xml,
)

FROZEN_UTC = "2026-11-07T15:04:05Z"
NCBI_KEY_SENTINEL = "SENTINEL_NCBI_KEY_7a21"


def _freeze_clock() -> None:
    pubmed_clinical_search._utc_now_iso = lambda: FROZEN_UTC


class _HttpBody:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self.status_code = status
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> bool:
        return False


@contextlib.contextmanager
def patched_urlopen(router):
    original = urllib.request.urlopen

    def _open(req, timeout=15):
        url = getattr(req, "full_url", str(req))
        outcome = router(url)
        if isinstance(outcome, BaseException):
            raise outcome
        status, body = outcome
        if isinstance(body, str):
            body = body.encode("utf-8")
        if status >= 400:
            raise urllib.error.HTTPError(
                url,
                status,
                "status",
                EmailMessage(),
                io.BytesIO(body),
            )
        return _HttpBody(status, body)

    urllib.request.urlopen = _open
    try:
        yield
    finally:
        urllib.request.urlopen = original


ESEARCH_EMPTY = """<?xml version="1.0" encoding="UTF-8" ?>
<eSearchResult>
  <Count>0</Count>
  <RetMax>0</RetMax>
  <RetStart>0</RetStart>
  <IdList></IdList>
</eSearchResult>
"""

ESEARCH_TWO = """<?xml version="1.0" encoding="UTF-8" ?>
<eSearchResult>
  <Count>2</Count>
  <RetMax>2</RetMax>
  <RetStart>0</RetStart>
  <IdList>
    <Id>11111111</Id>
    <Id>22222222</Id>
  </IdList>
</eSearchResult>
"""

ESEARCH_ONE = """<?xml version="1.0" encoding="UTF-8" ?>
<eSearchResult>
  <Count>1</Count>
  <RetMax>1</RetMax>
  <RetStart>0</RetStart>
  <IdList>
    <Id>11111111</Id>
  </IdList>
</eSearchResult>
"""

STRUCTURED_ARTICLE_XML = """<?xml version="1.0" ?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID Version="1">11111111</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><Year>2023</Year><Month>Jan</Month></PubDate>
          </JournalIssue>
          <Title>The New England journal of medicine</Title>
        </Journal>
        <ArticleTitle>Empagliflozin in Patients with Chronic Kidney Disease.</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Kidney outcomes were uncertain.</AbstractText>
          <AbstractText Label="METHODS">Patients were randomized.</AbstractText>
          <AbstractText Label="RESULTS">Progression was lower with empagliflozin.</AbstractText>
          <AbstractText Label="CONCLUSIONS">Empagliflozin reduced kidney disease progression.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author ValidYN="Y">
            <LastName>Herrington</LastName>
            <ForeName>William G</ForeName>
            <Initials>WG</Initials>
          </Author>
          <Author ValidYN="Y">
            <LastName>Staplin</LastName>
            <ForeName>Natalie</ForeName>
            <Initials>N</Initials>
          </Author>
          <Author ValidYN="Y">
            <CollectiveName>The EMPA-KIDNEY Collaborative Group</CollectiveName>
          </Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""

MISSING_ABSTRACT_XML = """<?xml version="1.0" ?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID Version="1">22222222</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><MedlineDate>2021 Jan-Feb</MedlineDate></PubDate>
          </JournalIssue>
          <Title>Example Clinical Journal</Title>
        </Journal>
        <ArticleTitle>A paper without an abstract.</ArticleTitle>
        <AuthorList>
          <Author>
            <LastName>Nguyen</LastName>
            <Initials>T</Initials>
          </Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""

TWO_ARTICLE_XML = """<?xml version="1.0" ?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID Version="1">11111111</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><Year>2023</Year></PubDate>
          </JournalIssue>
          <Title>The New England journal of medicine</Title>
        </Journal>
        <ArticleTitle>Empagliflozin in Patients with Chronic Kidney Disease.</ArticleTitle>
        <Abstract>
          <AbstractText Label="BACKGROUND">Kidney outcomes were uncertain.</AbstractText>
          <AbstractText Label="METHODS">Patients were randomized.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author>
            <LastName>Herrington</LastName>
            <Initials>WG</Initials>
          </Author>
          <Author>
            <CollectiveName>The EMPA-KIDNEY Collaborative Group</CollectiveName>
          </Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
  <PubmedArticle>
    <MedlineCitation>
      <PMID Version="1">22222222</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><MedlineDate>2021 Jan-Feb</MedlineDate></PubDate>
          </JournalIssue>
          <Title>Example Clinical Journal</Title>
        </Journal>
        <ArticleTitle>A paper without an abstract.</ArticleTitle>
        <AuthorList>
          <Author>
            <LastName>Nguyen</LastName>
            <Initials>T</Initials>
          </Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""

PARTIAL_ARTICLE_XML = """<?xml version="1.0" ?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <PMID Version="1">11111111</PMID>
      <Article>
        <Journal>
          <JournalIssue>
            <PubDate><Year>2023</Year></PubDate>
          </JournalIssue>
          <Title>The New England journal of medicine</Title>
        </Journal>
        <ArticleTitle>Empagliflozin in Patients with Chronic Kidney Disease.</ArticleTitle>
        <Abstract>
          <AbstractText>Unstructured abstract text.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author>
            <LastName>Herrington</LastName>
            <Initials>WG</Initials>
          </Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
  </PubmedArticle>
</PubmedArticleSet>
"""


def _query_params(url: str) -> dict:
    parsed = urllib.parse.urlparse(url)
    return {k: v[-1] for k, v in urllib.parse.parse_qs(parsed.query).items()}


async def run_pubmed_tests() -> int:
    checks = 0

    def check(condition: bool, message: str) -> None:
        nonlocal checks
        if not condition:
            raise AssertionError(message)
        checks += 1

    print("=== PubMed clinical search regressions (mocked upstream, no network) ===")
    original_clock = pubmed_clinical_search._utc_now_iso
    _freeze_clock()
    try:
        await _run_pubmed_tests(check)
        print(f"  [PASS] {checks} PubMed checks passed.")
        return checks
    finally:
        pubmed_clinical_search._utc_now_iso = original_clock


async def _run_pubmed_tests(check) -> None:
    # Query construction: unfiltered term stays as the user query.
    term_all = build_search_term("SGLT2 inhibitors heart failure", "all")
    check(term_all == "SGLT2 inhibitors heart failure", term_all)
    check("[pt]" not in term_all, term_all)

    term_rct = build_search_term("SGLT2 inhibitors heart failure", "rct")
    check("SGLT2 inhibitors heart failure" in term_rct, term_rct)
    check('"randomized controlled trial"[pt]' in term_rct.lower() or "randomized controlled trial[pt]" in term_rct.lower(), term_rct)

    term_meta = build_search_term("SGLT2 inhibitors heart failure", "meta-analysis")
    check("meta-analysis[pt]" in term_meta.lower() or '"meta-analysis"[pt]' in term_meta.lower(), term_meta)

    term_guide = build_search_term("heart failure", "guideline")
    lowered = term_guide.lower()
    check('"practice guideline"[pt]' in lowered, term_guide)
    check('"guideline"[pt]' in lowered, term_guide)

    # Aliases map to the same PubMed publication-type tags.
    check(build_search_term("ckd", "randomized controlled trial") == build_search_term("ckd", "rct"), "rct alias")
    check(build_search_term("ckd", "meta analysis") == build_search_term("ckd", "meta-analysis"), "meta alias")
    check(build_search_term("ckd", "practice guideline") == build_search_term("ckd", "guideline"), "guideline alias")

    params = build_esearch_params(
        query="SGLT2 inhibitors heart failure",
        article_type="rct",
        max_results=5,
        min_date="2020/01/01",
        max_date="2024/12/31",
        years_back=0,
        api_key="",
        email="",
    )
    check(params["db"] == "pubmed", params)
    check(params["retmode"] == "xml", params)
    check(params["retmax"] == "5", params)
    check(params["tool"] == pubmed_clinical_search.NCBI_TOOL, params)
    check(params["datetype"] == "pdat", params)
    check(params["mindate"] == "2020/01/01", params)
    check(params["maxdate"] == "2024/12/31", params)
    check("api_key" not in params, params)
    check('"randomized controlled trial"[pt]' in params["term"].lower() or "randomized controlled trial[pt]" in params["term"].lower(), params["term"])

    params_years = build_esearch_params(
        query="heart failure",
        article_type="all",
        max_results=3,
        min_date="",
        max_date="",
        years_back=5,
        api_key="",
        email="",
        today="2026-12-19",
    )
    check(params_years["datetype"] == "pdat", params_years)
    check(params_years["mindate"] == "2021/12/19", params_years)
    check(params_years["maxdate"] == "2026/12/19", params_years)

    params_key = build_esearch_params(
        query="heart failure",
        article_type="all",
        max_results=3,
        min_date="",
        max_date="",
        years_back=0,
        api_key=NCBI_KEY_SENTINEL,
        email="clinician@example.com",
    )
    check(params_key["api_key"] == NCBI_KEY_SENTINEL, "api key missing from request params")
    check(params_key["email"] == "clinician@example.com", params_key)
    check("mindate" not in params_key and "maxdate" not in params_key, params_key)

    # XML parsing: esearch IDs and counts.
    parsed_search = parse_esearch_xml(ESEARCH_TWO)
    check(parsed_search["count"] == 2, parsed_search)
    check(parsed_search["ids"] == ["11111111", "22222222"], parsed_search)
    empty_search = parse_esearch_xml(ESEARCH_EMPTY)
    check(empty_search["count"] == 0 and empty_search["ids"] == [], empty_search)

    # Structured abstract labels stay readable.
    structured = parse_pubmed_xml(STRUCTURED_ARTICLE_XML)
    check(len(structured) == 1, structured)
    paper = structured[0]
    check(paper["pmid"] == "11111111", paper)
    check(paper["title"] == "Empagliflozin in Patients with Chronic Kidney Disease.", paper)
    check(paper["journal"] == "The New England journal of medicine", paper)
    check(paper["year"] == "2023", paper)
    check(paper["url"] == "https://pubmed.ncbi.nlm.nih.gov/11111111/", paper)
    check("BACKGROUND: Kidney outcomes were uncertain." in paper["abstract"], paper["abstract"])
    check("METHODS: Patients were randomized." in paper["abstract"], paper["abstract"])
    check("RESULTS: Progression was lower with empagliflozin." in paper["abstract"], paper["abstract"])
    check("CONCLUSIONS: Empagliflozin reduced kidney disease progression." in paper["abstract"], paper["abstract"])
    check(paper["authors"] == "Herrington WG, Staplin N, The EMPA-KIDNEY Collaborative Group", paper["authors"])

    missing = parse_pubmed_xml(MISSING_ABSTRACT_XML)[0]
    check(missing["abstract"] == "Abstract not available.", missing)
    check(missing["year"] == "2021", missing)
    check(missing["authors"] == "Nguyen T", missing)

    # Direct helper coverage for author and abstract formatting.
    check(
        format_authors(
            [
                {"last_name": "Herrington", "initials": "WG", "fore_name": "William G", "collective_name": ""},
                {"last_name": "Staplin", "initials": "N", "fore_name": "Natalie", "collective_name": ""},
                {"last_name": "", "initials": "", "fore_name": "", "collective_name": "The EMPA-KIDNEY Collaborative Group"},
            ]
        )
        == "Herrington WG, Staplin N, The EMPA-KIDNEY Collaborative Group",
        "multi-author formatting",
    )
    check(format_abstract([]) == "Abstract not available.", "empty abstract fallback")
    check(
        format_abstract([("BACKGROUND", "One."), ("METHODS", "Two.")]) == "BACKGROUND: One. METHODS: Two.",
        "structured abstract formatting",
    )
    check(format_abstract([("", "Plain abstract.")]) == "Plain abstract.", "unstructured abstract")
    long_authors = [
        {"last_name": f"Author{i}", "initials": "A", "fore_name": "", "collective_name": ""}
        for i in range(1, 11)
    ]
    formatted_long = format_authors(long_authors)
    check(formatted_long.startswith("Author1 A, Author2 A"), formatted_long)
    check(formatted_long.endswith(", et al."), formatted_long)
    check("Author9 A" not in formatted_long, formatted_long)

    tool = PubMedTools()
    check(tool.valves.NCBI_API_KEY == "", "API key valve must default empty")

    seen_urls = []

    def route_ok(url: str):
        seen_urls.append(url)
        params = _query_params(url)
        check(params.get("tool") == pubmed_clinical_search.NCBI_TOOL, url)
        check(params.get("retmode") == "xml", url)
        if "esearch.fcgi" in url:
            check("randomized controlled trial[pt]" in params.get("term", "").lower() or '"randomized controlled trial"[pt]' in params.get("term", "").lower(), url)
            check(params.get("mindate") == "2020", url)
            check(params.get("maxdate") == "2024", url)
            return 200, ESEARCH_TWO
        if "efetch.fcgi" in url:
            check(params.get("id") == "11111111,22222222", url)
            return 200, TWO_ARTICLE_XML
        raise AssertionError(url)

    with patched_urlopen(route_ok):
        out_ok = await tool.search_pubmed(
            query="SGLT2 inhibitors heart failure",
            article_type="rct",
            min_date="2020",
            max_date="2024",
            max_results=5,
        )
    check("status: ok" in out_ok, out_ok)
    check("match_count: 2" in out_ok, out_ok)
    check(f"retrieved_at_utc: {FROZEN_UTC}" in out_ok, out_ok)
    check("ncbi_eutilities: used" in out_ok, out_ok)
    check("Empagliflozin in Patients with Chronic Kidney Disease." in out_ok, out_ok)
    check("Herrington WG, The EMPA-KIDNEY Collaborative Group" in out_ok, out_ok)
    check("The New England journal of medicine" in out_ok, out_ok)
    check("https://pubmed.ncbi.nlm.nih.gov/11111111/" in out_ok, out_ok)
    check("BACKGROUND: Kidney outcomes were uncertain." in out_ok, out_ok)
    check("Abstract not available." in out_ok, out_ok)
    check("A paper without an abstract." in out_ok, out_ok)
    check("\u2014" not in out_ok and "\u2013" not in out_ok, out_ok)
    check(any("esearch.fcgi" in url for url in seen_urls), seen_urls)
    check(any("efetch.fcgi" in url for url in seen_urls), seen_urls)

    def route_empty(url: str):
        if "esearch.fcgi" in url:
            return 200, ESEARCH_EMPTY
        raise AssertionError("efetch should not run after an empty esearch: " + url)

    with patched_urlopen(route_empty):
        out_zero = await tool.search_pubmed(query="notapaperzzzz")
    check("status: no_match" in out_zero, out_zero)
    check("match_count: 0" in out_zero, out_zero)
    check("status: error" not in out_zero, out_zero)
    check("not a finding of zero matching records" not in out_zero, out_zero)

    def route_timeout(_url: str):
        raise TimeoutError("timed out")

    with patched_urlopen(route_timeout):
        out_timeout = await tool.search_pubmed(query="heart failure")
    check("status: error" in out_timeout, out_timeout)
    check("error_type: timeout" in out_timeout, out_timeout)
    check("match_count: unavailable" in out_timeout, out_timeout)
    check("not a finding of zero matching records" in out_timeout, out_timeout)
    check("status: no_match" not in out_timeout, out_timeout)

    def route_429(url: str):
        return 429, b"Too Many Requests"

    with patched_urlopen(route_429):
        out_429 = await tool.search_pubmed(query="heart failure")
    check("status: error" in out_429, out_429)
    check("error_type: http_error" in out_429, out_429)
    check("http_status=429" in out_429, out_429)
    check("not a finding of zero matching records" in out_429, out_429)
    check("status: no_match" not in out_429, out_429)

    def route_http_500(url: str):
        return 500, b"server error"

    with patched_urlopen(route_http_500):
        out_500 = await tool.search_pubmed(query="heart failure")
    check("status: error" in out_500 and "http_status=500" in out_500, out_500)
    check("not a finding of zero matching records" in out_500, out_500)

    def route_malformed(url: str):
        if "esearch.fcgi" in url:
            return 200, b"<eSearchResult><Count>1</Count>"
        raise AssertionError(url)

    with patched_urlopen(route_malformed):
        out_bad = await tool.search_pubmed(query="heart failure")
    check("status: error" in out_bad, out_bad)
    check("error_type: malformed_response" in out_bad, out_bad)
    check("not a finding of zero matching records" in out_bad, out_bad)

    def route_partial(url: str):
        if "esearch.fcgi" in url:
            return 200, ESEARCH_TWO
        if "efetch.fcgi" in url:
            return 200, PARTIAL_ARTICLE_XML
        raise AssertionError(url)

    with patched_urlopen(route_partial):
        out_partial = await tool.search_pubmed(query="heart failure")
    check("status: partial" in out_partial, out_partial)
    check("11111111" in out_partial, out_partial)
    check("Unstructured abstract text." in out_partial, out_partial)
    check("not a finding of zero matching records" in out_partial, out_partial)

    def route_efetch_fail(url: str):
        if "esearch.fcgi" in url:
            return 200, ESEARCH_ONE
        if "efetch.fcgi" in url:
            return 503, b"unavailable"
        raise AssertionError(url)

    with patched_urlopen(route_efetch_fail):
        out_fetch_fail = await tool.search_pubmed(query="heart failure")
    check("status: error" in out_fetch_fail, out_fetch_fail)
    check("http_status=503" in out_fetch_fail, out_fetch_fail)
    check("not a finding of zero matching records" in out_fetch_fail, out_fetch_fail)

    tool.valves.NCBI_API_KEY = NCBI_KEY_SENTINEL
    keyed_urls = []

    def route_key(url: str):
        keyed_urls.append(url)
        params = _query_params(url)
        check(params.get("api_key") == NCBI_KEY_SENTINEL, url)
        if "esearch.fcgi" in url:
            return 200, ESEARCH_ONE
        if "efetch.fcgi" in url:
            return 200, STRUCTURED_ARTICLE_XML
        raise AssertionError(url)

    with patched_urlopen(route_key):
        out_key = await tool.search_pubmed(query="empagliflozin ckd", article_type="rct")
    check("status: ok" in out_key, out_key)
    check(NCBI_KEY_SENTINEL not in out_key, "API key leaked into the report")
    check(all(NCBI_KEY_SENTINEL in url for url in keyed_urls), keyed_urls)
    tool.valves.NCBI_API_KEY = ""

    out_blank = await tool.search_pubmed(query="  ")
    check("status: invalid_input" in out_blank, out_blank)
    check("match_count: 0" not in out_blank, out_blank)

    out_bad_type = await tool.search_pubmed(query="heart failure", article_type="case-series")
    check("status: invalid_input" in out_bad_type, out_bad_type)

    out_bad_date = await tool.search_pubmed(query="heart failure", min_date="January 2020")
    check("status: invalid_input" in out_bad_date, out_bad_date)

    out_bad_years = await tool.search_pubmed(query="heart failure", years_back=-1)
    check("status: invalid_input" in out_bad_years, out_bad_years)

    captured_retmax = []

    def route_cap(url: str):
        params = _query_params(url)
        if "esearch.fcgi" in url:
            captured_retmax.append(params.get("retmax"))
            return 200, ESEARCH_EMPTY
        raise AssertionError(url)

    with patched_urlopen(route_cap):
        await tool.search_pubmed(query="heart failure", max_results=99)
    check(captured_retmax == ["10"], captured_retmax)

    with patched_urlopen(route_cap):
        await tool.search_pubmed(query="heart failure", max_results=0)
    check(captured_retmax[-1] == "1", captured_retmax)


if __name__ == "__main__":
    asyncio.run(run_pubmed_tests())
