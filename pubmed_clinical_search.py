"""
title: PubMed Clinical Literature Search
author: Stuart Brigham, MD
author_url: https://github.com/skbrig02-coder/openwebui-clinical-tools
description: Searches PubMed through NCBI E-utilities (esearch.fcgi and efetch.fcgi XML) and returns titles, authors, journal, year, PMID links, and abstracts. Supports publication-date and article-type filters. Works without an API key. Reports use a UTC retrieval timestamp and keep a successful match count of 0 separate from timeouts, HTTP errors, rate limits, and malformed XML.
required_open_webui_version: 0.4.0
requirements: httpx, pydantic
version: 1.0.0
license: Copyright (c) 2026 Stuart Brigham, MD (Free to use with attribution to Stuart Brigham, MD)
"""

import asyncio
import datetime
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

try:
    from pydantic import BaseModel, Field
except ImportError:
    class BaseModel:  # type: ignore
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)

    def Field(default: Any = None, **kwargs: Any) -> Any:  # type: ignore
        return default

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None  # type: ignore


NCBI_TOOL = "openwebui_clinical_pubmed_search"
ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
EFETCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
MAX_RESULTS_CAP = 10
DEFAULT_MAX_RESULTS = 5
ABSTRACT_MAX_CHARS = 1800
AUTHOR_DISPLAY_CAP = 8
_DATE_RE = re.compile(r"^(\d{4})(?:/(\d{2})(?:/(\d{2}))?)?$")
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")

_ARTICLE_TYPE_TAGS = {
    "all": "",
    "rct": '"randomized controlled trial"[pt]',
    "meta-analysis": '"meta-analysis"[pt]',
    "guideline": '("practice guideline"[pt] OR "guideline"[pt])',
}
_ARTICLE_TYPE_ALIASES = {
    "": "all",
    "all": "all",
    "any": "all",
    "unfiltered": "all",
    "rct": "rct",
    "randomized controlled trial": "rct",
    "randomised controlled trial": "rct",
    "randomized_controlled_trial": "rct",
    "meta-analysis": "meta-analysis",
    "meta analysis": "meta-analysis",
    "meta_analysis": "meta-analysis",
    "metaanalysis": "meta-analysis",
    "guideline": "guideline",
    "guidelines": "guideline",
    "practice guideline": "guideline",
    "practice_guideline": "guideline",
}


def _clean(text: str, max_len: int = 0) -> str:
    if not text:
        return ""
    s = " ".join(str(text).replace("\u2014", " - ").replace("\u2013", "-").split())
    if max_len and len(s) > max_len:
        return s[:max_len] + "... [truncated]"
    return s


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


class Upstream:
    def __init__(self, status_code: int = 0, payload: Any = None, error_type: str = "", detail: str = ""):
        self.status_code = int(status_code or 0)
        self.payload = payload
        self.error_type = error_type or ""
        self.detail = detail or ""


def _classify_xml_body(status_code: int, raw: str) -> Upstream:
    if status_code == 200:
        if not (raw or "").strip():
            return Upstream(status_code, None, "malformed_response", "Response body was empty.")
        return Upstream(status_code, raw, "", "")
    return Upstream(status_code, None, "http_error", f"HTTP {status_code}")


def _upstream_from_exception(exc: BaseException) -> Upstream:
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timeout" in type(exc).__name__.lower():
        return Upstream(0, None, "timeout", "Request timed out.")
    return Upstream(0, None, "network_error", "Network request failed.")


def _sync_get_xml(url: str, params: Dict[str, str], timeout: float) -> Upstream:
    full_url = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    req = urllib.request.Request(
        full_url,
        headers={"User-Agent": "OpenWebUI-Clinical-Tools/1.1", "Accept": "application/xml"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return _classify_xml_body(getattr(resp, "status", 200) or 200, raw)
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        return _classify_xml_body(exc.code, raw)
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return Upstream(0, None, "timeout", "Request timed out.")
        return Upstream(0, None, "network_error", "Network request failed.")
    except (TimeoutError, socket.timeout):
        return Upstream(0, None, "timeout", "Request timed out.")
    except Exception as exc:
        return _upstream_from_exception(exc)


async def _async_get_xml(url: str, params: Dict[str, str], timeout: float) -> Upstream:
    if httpx is not None:
        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                headers={"User-Agent": "OpenWebUI-Clinical-Tools/1.1", "Accept": "application/xml"},
            ) as client:
                resp = await client.get(url, params=params)
                return _classify_xml_body(resp.status_code, resp.text)
        except Exception as exc:
            return _upstream_from_exception(exc)
    return await asyncio.to_thread(_sync_get_xml, url, params, timeout)


def normalize_article_type(article_type: str) -> str:
    key = " ".join((article_type or "").strip().lower().replace("_", " ").split())
    if key in _ARTICLE_TYPE_ALIASES:
        return _ARTICLE_TYPE_ALIASES[key]
    compact = key.replace(" ", "-")
    if compact in _ARTICLE_TYPE_ALIASES:
        return _ARTICLE_TYPE_ALIASES[compact]
    raise ValueError(
        "article_type must be one of: all, rct, meta-analysis, guideline."
    )


def build_search_term(query: str, article_type: str = "all") -> str:
    q = (query or "").strip()
    normalized = normalize_article_type(article_type)
    tag = _ARTICLE_TYPE_TAGS[normalized]
    if tag:
        return f"({q}) AND {tag}"
    return q


def normalize_pubmed_date(value: str) -> str:
    raw = (value or "").strip().replace("-", "/")
    if not raw:
        return ""
    match = _DATE_RE.match(raw)
    if not match:
        raise ValueError("Dates must use YYYY, YYYY/MM, or YYYY/MM/DD.")
    year, month, day = match.group(1), match.group(2), match.group(3)
    if month and not (1 <= int(month) <= 12):
        raise ValueError("Dates must use YYYY, YYYY/MM, or YYYY/MM/DD.")
    if day and not (1 <= int(day) <= 31):
        raise ValueError("Dates must use YYYY, YYYY/MM, or YYYY/MM/DD.")
    parts = [year]
    if month:
        parts.append(month)
    if day:
        parts.append(day)
    return "/".join(parts)


def _shift_years(iso_date: str, years_back: int) -> str:
    year, month, day = [int(part) for part in iso_date.split("-")]
    target_year = year - years_back
    try:
        shifted = datetime.date(target_year, month, day)
    except ValueError:
        shifted = datetime.date(target_year, month, 28)
    return shifted.strftime("%Y/%m/%d")


def clamp_max_results(max_results: Any, default: int = DEFAULT_MAX_RESULTS) -> int:
    try:
        value = int(max_results)
    except (TypeError, ValueError):
        value = int(default or DEFAULT_MAX_RESULTS)
    if value <= 0:
        value = 1
    return max(1, min(value, MAX_RESULTS_CAP))


def build_esearch_params(
    query: str,
    article_type: str = "all",
    max_results: int = DEFAULT_MAX_RESULTS,
    min_date: str = "",
    max_date: str = "",
    years_back: int = 0,
    api_key: str = "",
    email: str = "",
    today: str = "",
) -> Dict[str, str]:
    params = {
        "db": "pubmed",
        "term": build_search_term(query, article_type),
        "retmax": str(clamp_max_results(max_results)),
        "retmode": "xml",
        "tool": NCBI_TOOL,
        "sort": "relevance",
    }
    start = normalize_pubmed_date(min_date) if min_date else ""
    end = normalize_pubmed_date(max_date) if max_date else ""
    years = int(years_back or 0)
    if years < 0:
        raise ValueError("years_back must be 0 or a positive integer.")
    if years and not start:
        current = today or _today_iso()
        start = _shift_years(current, years)
        if not end:
            end = current.replace("-", "/")
    if start or end:
        params["datetype"] = "pdat"
        if start:
            params["mindate"] = start
        if end:
            params["maxdate"] = end
        elif start:
            params["maxdate"] = (today or _today_iso()).replace("-", "/")
    if (api_key or "").strip():
        params["api_key"] = api_key.strip()
    if (email or "").strip():
        params["email"] = email.strip()
    return params


def _public_params(params: Dict[str, str]) -> Dict[str, str]:
    return {k: v for k, v in params.items() if k != "api_key"}


def _parse_xml(raw: str) -> ET.Element:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("malformed_response") from exc
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def parse_esearch_xml(raw: str) -> Dict[str, Any]:
    root = _parse_xml(raw)
    error_el = root.find("ERROR")
    if error_el is not None and _clean("".join(error_el.itertext())):
        raise ValueError("malformed_response")
    count_text = (root.findtext("Count") or "").strip()
    if not count_text.isdigit():
        raise ValueError("malformed_response")
    ids = []
    for id_el in root.findall("./IdList/Id"):
        pmid = (id_el.text or "").strip()
        if pmid:
            ids.append(pmid)
    return {"count": int(count_text), "ids": ids}


def _element_text(el: Optional[ET.Element]) -> str:
    if el is None:
        return ""
    return _clean("".join(el.itertext()))


def format_authors(authors: List[Dict[str, str]]) -> str:
    names = []
    for author in authors:
        collective = _clean(author.get("collective_name") or "")
        if collective:
            names.append(collective)
            continue
        last = _clean(author.get("last_name") or "")
        initials = _clean(author.get("initials") or "")
        fore = _clean(author.get("fore_name") or "")
        if last and initials:
            names.append(f"{last} {initials}")
        elif last and fore:
            names.append(f"{last} {fore}")
        elif last:
            names.append(last)
        elif fore:
            names.append(fore)
    if not names:
        return "Authors not listed."
    if len(names) > AUTHOR_DISPLAY_CAP:
        return ", ".join(names[:AUTHOR_DISPLAY_CAP]) + ", et al."
    return ", ".join(names)


def format_abstract(sections: List[Tuple[str, str]]) -> str:
    parts = []
    for label, text in sections:
        cleaned = _clean(text)
        if not cleaned:
            continue
        label_clean = _clean(label)
        if label_clean:
            parts.append(f"{label_clean}: {cleaned}")
        else:
            parts.append(cleaned)
    if not parts:
        return "Abstract not available."
    return _clean(" ".join(parts), ABSTRACT_MAX_CHARS)


def _publication_year(article: ET.Element) -> str:
    year = (article.findtext("./Journal/JournalIssue/PubDate/Year") or "").strip()
    if year:
        return year
    medline = article.findtext("./Journal/JournalIssue/PubDate/MedlineDate") or ""
    match = _YEAR_RE.search(medline)
    if match:
        return match.group(0)
    article_year = (article.findtext("./ArticleDate/Year") or "").strip()
    return article_year


def _parse_authors(article: ET.Element) -> str:
    authors = []
    for author_el in article.findall("./AuthorList/Author"):
        authors.append(
            {
                "last_name": author_el.findtext("LastName") or "",
                "fore_name": author_el.findtext("ForeName") or "",
                "initials": author_el.findtext("Initials") or "",
                "collective_name": author_el.findtext("CollectiveName") or "",
            }
        )
    return format_authors(authors)


def _parse_abstract(article: ET.Element) -> str:
    sections = []
    abstract_el = article.find("./Abstract")
    if abstract_el is None:
        return format_abstract([])
    for text_el in abstract_el.findall("./AbstractText"):
        sections.append((text_el.get("Label") or text_el.get("NlmCategory") or "", _element_text(text_el)))
    if not sections:
        other = _element_text(abstract_el)
        if other:
            sections.append(("", other))
    return format_abstract(sections)


def parse_pubmed_xml(raw: str) -> List[Dict[str, str]]:
    root = _parse_xml(raw)
    papers = []
    for article_wrap in list(root.findall("./PubmedArticle")) + list(root.findall("./PubmedBookArticle")):
        citation = article_wrap.find("./MedlineCitation")
        if citation is None:
            citation = article_wrap.find("./BookDocument")
        if citation is None:
            continue
        pmid = (citation.findtext("PMID") or "").strip()
        article = citation.find("./Article")
        if article is None:
            article = citation
        title = _element_text(article.find("./ArticleTitle")) or _element_text(citation.find("./ArticleTitle"))
        journal = _element_text(article.find("./Journal/Title")) or _element_text(
            article.find("./Journal/ISOAbbreviation")
        )
        if not pmid:
            continue
        papers.append(
            {
                "pmid": pmid,
                "title": title or "Untitled",
                "authors": _parse_authors(article),
                "journal": journal or "Journal not listed.",
                "year": _publication_year(article) or "Year not listed.",
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/",
                "abstract": _parse_abstract(article),
            }
        )
    return papers


def _invalid_lookup(message: str) -> str:
    return "\n".join(
        [
            message,
            "- status: invalid_input",
            "- provenance: live_http",
            f"- checked_at_utc: {_utc_now_iso()}",
            "- ncbi_eutilities: used",
            "- note: No upstream request was sent.",
        ]
    )


_UPSTREAM_FAILURE_NOTE = "Upstream request failed. This result is not a finding of zero matching records."


def _error_report(error_type: str, http_status: int, endpoint: str) -> str:
    return "\n".join(
        [
            "# PubMed Clinical Literature Search Results",
            "",
            "## Retrieval record",
            "- status: error",
            "- match_count: unavailable",
            f"- retrieved_at_utc: {_utc_now_iso()}",
            "- provenance: live_http",
            "- ncbi_eutilities: used",
            f"- pubmed: status=error error_type: {error_type} http_status={http_status}",
            f"- note: {_UPSTREAM_FAILURE_NOTE}",
            f"- endpoint: {endpoint}",
        ]
    )


class Tools:
    class Valves(BaseModel):
        NCBI_API_KEY: str = Field(
            default="",
            description="Optional NCBI API key for higher E-utilities rate limits. Leave blank to use the free public tier.",
        )
        NCBI_EMAIL: str = Field(
            default="",
            description="Optional contact email sent to NCBI as the email parameter. Leave blank if unused.",
        )
        TIMEOUT_SECONDS: int = Field(
            default=15,
            description="HTTP request timeout in seconds for NCBI E-utilities.",
            ge=5,
            le=60,
        )
        DEFAULT_MAX_RESULTS: int = Field(
            default=5,
            description="Default number of PubMed records returned (1 to 10).",
            ge=1,
            le=10,
        )

    def __init__(self):
        self.valves = self.Valves()
        self.esearch_url = ESEARCH_URL
        self.efetch_url = EFETCH_URL

    def _request_pause_seconds(self) -> float:
        if (self.valves.NCBI_API_KEY or "").strip():
            return 0.11
        return 0.34

    async def search_pubmed(
        self,
        query: str,
        article_type: str = "all",
        min_date: str = "",
        max_date: str = "",
        years_back: int = 0,
        max_results: int = 5,
    ) -> str:
        """
        Search PubMed clinical literature through NCBI E-utilities.
        Calls `esearch.fcgi` to find PMIDs, then `efetch.fcgi` XML to return titles,
        authors, journal, publication year, PubMed links, and abstracts.

        :param query: Clinical literature query (e.g., 'SGLT2 inhibitors heart failure', 'empagliflozin CKD').
        :param article_type: Filter: 'all', 'rct' (Randomized Controlled Trial), 'meta-analysis' (Meta-Analysis), or 'guideline' (Practice Guideline / Guideline).
        :param min_date: Optional publication start date as YYYY, YYYY/MM, or YYYY/MM/DD.
        :param max_date: Optional publication end date as YYYY, YYYY/MM, or YYYY/MM/DD.
        :param years_back: Optional lookback window in years. Used when min_date is empty.
        :param max_results: Maximum papers to return (1 to 10). Default 5.
        :return: Structured Markdown list of matching PubMed records with PMID links and abstracts.
        """
        q = (query or "").strip()
        if not q:
            return _invalid_lookup("Error: query is required.")

        try:
            normalized_type = normalize_article_type(article_type)
            years = int(years_back or 0)
            if years < 0:
                raise ValueError("years_back must be 0 or a positive integer.")
            if min_date:
                normalize_pubmed_date(min_date)
            if max_date:
                normalize_pubmed_date(max_date)
        except (TypeError, ValueError) as exc:
            return _invalid_lookup(f"Error: {exc}")

        requested = self.valves.DEFAULT_MAX_RESULTS if max_results is None else max_results
        limit = clamp_max_results(requested, self.valves.DEFAULT_MAX_RESULTS)
        try:
            search_params = build_esearch_params(
                query=q,
                article_type=normalized_type,
                max_results=limit,
                min_date=min_date or "",
                max_date=max_date or "",
                years_back=years,
                api_key=self.valves.NCBI_API_KEY or "",
                email=self.valves.NCBI_EMAIL or "",
            )
        except ValueError as exc:
            return _invalid_lookup(f"Error: {exc}")

        timeout_s = float(self.valves.TIMEOUT_SECONDS)
        public_search = f"{self.esearch_url}?{urllib.parse.urlencode(_public_params(search_params))}"
        fetched = await _async_get_xml(self.esearch_url, search_params, timeout_s)
        if fetched.error_type or fetched.status_code != 200 or not isinstance(fetched.payload, str):
            error_type = fetched.error_type or ("malformed_response" if fetched.status_code == 200 else "http_error")
            return _error_report(error_type, fetched.status_code, public_search)

        try:
            search = parse_esearch_xml(fetched.payload)
        except ValueError:
            return _error_report("malformed_response", fetched.status_code, public_search)

        ids = search["ids"][:limit]
        if not ids:
            return "\n".join(
                [
                    "# PubMed Clinical Literature Search Results",
                    "",
                    "## Retrieval record",
                    "- status: no_match",
                    "- match_count: 0",
                    f"- total_count: {search['count']}",
                    f"- retrieved_at_utc: {_utc_now_iso()}",
                    "- provenance: live_http",
                    "- ncbi_eutilities: used",
                    "- note: PubMed responded successfully and the match count is 0.",
                    f"- query: {search_params['term']}",
                    f"- endpoint: {public_search}",
                ]
            )

        await asyncio.sleep(self._request_pause_seconds())

        fetch_params = {
            "db": "pubmed",
            "id": ",".join(ids),
            "retmode": "xml",
            "rettype": "abstract",
            "tool": NCBI_TOOL,
        }
        if (self.valves.NCBI_API_KEY or "").strip():
            fetch_params["api_key"] = self.valves.NCBI_API_KEY.strip()
        if (self.valves.NCBI_EMAIL or "").strip():
            fetch_params["email"] = self.valves.NCBI_EMAIL.strip()

        public_fetch = f"{self.efetch_url}?{urllib.parse.urlencode(_public_params(fetch_params))}"
        fetched_records = await _async_get_xml(self.efetch_url, fetch_params, timeout_s)
        if fetched_records.error_type or fetched_records.status_code != 200 or not isinstance(fetched_records.payload, str):
            error_type = fetched_records.error_type or (
                "malformed_response" if fetched_records.status_code == 200 else "http_error"
            )
            return _error_report(error_type, fetched_records.status_code, public_fetch)

        try:
            papers = parse_pubmed_xml(fetched_records.payload)
        except ValueError:
            return _error_report("malformed_response", fetched_records.status_code, public_fetch)

        papers_by_pmid = {paper["pmid"]: paper for paper in papers}
        ordered = [papers_by_pmid[pmid] for pmid in ids if pmid in papers_by_pmid]
        if not ordered:
            return _error_report("malformed_response", fetched_records.status_code, public_fetch)

        partial = len(ordered) < len(ids)
        status = "partial" if partial else "ok"
        note = (
            "PubMed returned fewer parseable records than the search ID list. This is not a finding of zero matching records."
            if partial
            else "retrieved_at_utc is when this tool called NCBI E-utilities. Publication year is the source date."
        )
        lines = [
            "# PubMed Clinical Literature Search Results",
            "",
            "## Retrieval record",
            f"- status: {status}",
            f"- match_count: {len(ordered)}",
            f"- total_count: {search['count']}",
            f"- retrieved_at_utc: {_utc_now_iso()}",
            "- provenance: live_http",
            "- ncbi_eutilities: used",
            f"- note: {note}",
            f"- query: {search_params['term']}",
            f"- article_type: {normalized_type}",
            f"- **Total Matching Records:** {search['count']} (showing {len(ordered)})",
            f"- **ESearch Endpoint Called:** {public_search}",
            "",
        ]
        if partial:
            lines.insert(-1, f"- note: {_UPSTREAM_FAILURE_NOTE}")

        for idx, paper in enumerate(ordered, start=1):
            lines.append(f"## {idx}. {paper['title']}")
            lines.append(f"- **Authors:** {paper['authors']}")
            lines.append(f"- **Journal:** {paper['journal']}")
            lines.append(f"- **Publication Year:** {paper['year']}")
            lines.append(f"- **PMID:** {paper['pmid']}")
            lines.append(f"- **PubMed Link:** {paper['url']}")
            lines.append(f"- **Abstract:** {paper['abstract']}")
            lines.append("")

        return "\n".join(lines)
