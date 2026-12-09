"""
Pure utility functions (stateless, no network access).

Groups filename sanitizing, PDF detection, output-name formatting
and identifier-type detection.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, unquote

#: Characters forbidden in Windows filenames.
_FORBIDDEN_CHARS = r'[<>:"/\\|?*]'


def sanitize_filename(name: str) -> str:
    """
    Make a string usable as a filename.

    Replace characters forbidden on Windows (``< > : " / \\ | ? *``)
    with ``_``, convert spaces to ``_`` and cap at 150 characters.

    Args:
        name: Raw string (article title, DOI…).

    Returns:
        Sanitized string, usable as a filename.
    """
    name = re.sub(_FORBIDDEN_CHARS, "_", name)
    return re.sub(r"\s+", "_", name)[:150]


def is_pdf(data: bytes, min_size: int = 5000) -> bool:
    """
    Check that downloaded content really looks like a PDF.

    Args:
        data: Received binary content.
        min_size: Minimum size in bytes to consider the PDF valid.

    Returns:
        ``True`` if the content is large enough and starts with ``%PDF``.
    """
    return len(data) > min_size and data[:4] == b"%PDF"


def format_filename(author: str, year: str, fallback: str) -> str:
    """
    Format the filename as ``FirstAuthor_et_al_YEAR``.

    If the author or year is missing, use the provided ``fallback``
    (e.g. truncated title or identifier).

    Args:
        author: First author's family name (may be empty).
        year: Publication year (may be empty).
        fallback: Fallback text when author and year are both missing.

    Returns:
        Sanitized filename (without extension).
    """
    if author and year:
        return sanitize_filename(f"{author}_et_al_{year}")
    elif author:
        return sanitize_filename(f"{author}_et_al")
    elif year:
        return sanitize_filename(f"Unknown_et_al_{year}")
    else:
        return sanitize_filename(fallback)


#: DOI or PubMed links accepted as input (doi.org, dx.doi.org, pubmed).
_DOI_URL_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/(10\..+)$", re.IGNORECASE)
_PUBMED_URL_RE = re.compile(
    r"^https?://(?:www\.)?(?:pubmed\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pubmed)/(\d+)/?",
    re.IGNORECASE,
)


def detect_type(s: str) -> tuple[str, str]:
    """
    Detect the type of a user-entered identifier.

    Recognized formats: ``doi:10.…``, ``pmid:12345``, bare DOI (``10.…``),
    DOI links (``https://doi.org/10.…``, ``dx.doi.org``), PubMed links
    (``https://pubmed.ncbi.nlm.nih.gov/12345/``) and bare PMID (5 to 9
    digits).

    Args:
        s: Entered string (text-file line, input field…).

    Returns:
        Tuple ``(type, value)`` where type is ``"doi"``, ``"pmid"``
        or ``"unknown"``.
    """
    s = s.strip()
    low = s.lower()
    if low.startswith("doi:"):
        return "doi", s[4:].strip()
    if low.startswith("pmid:"):
        return "pmid", s[5:].strip()
    m = _DOI_URL_RE.match(s)
    if m:
        return "doi", unquote(m.group(1)).strip()
    m = _PUBMED_URL_RE.match(s)
    if m:
        return "pmid", m.group(1)
    if s.startswith("10."):
        return "doi", s
    if re.fullmatch(r"\d{5,9}", s):
        return "pmid", s
    return "unknown", s


def quote_doi(doi: str) -> str:
    """
    Percent-encode a DOI for use in a URL path.

    Old SICI-style DOIs contain ``<``, ``>``, ``;`` or ``#``, which break
    URLs when inserted raw (``#`` silently truncates the URL). The ``/``
    separators are kept.
    """
    return quote(doi.strip(), safe="/")


#: URL fragments typical of supplementary material (never the article).
_SUPPLEMENT_MARKERS = (
    "suppl", "supplement", "/mmc", "_mmc", "-mmc", "media-", "/si/",
    "_si.", "-si.", "esm", "moesm", "datasheet", "appendix",
)


def is_supplement_url(url: str) -> bool:
    """Heuristic: does this PDF URL point to supplementary material?"""
    u = url.lower().rsplit("?", 1)[0]
    return any(k in u for k in _SUPPLEMENT_MARKERS)


def write_bytes_atomic(path: Path, data: bytes) -> None:
    """
    Write a file atomically (temporary ``.part`` file, then rename).

    An interrupted write therefore never leaves a truncated file under the
    final name — which would otherwise be skipped as "already downloaded"
    on the next run.
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# ─────────────────────────────────────────────
#  BIBTEX
# ─────────────────────────────────────────────

#: Entry types that are not references.
_BIB_SKIP_TYPES = {"comment", "string", "preamble"}

#: Field name at the current position (``name =``).
_BIB_FIELD_RE = re.compile(r"[\s,]*([A-Za-z][\w\-:.]*)\s*=\s*")


def _bib_matching_brace(s: str, i: int) -> int:
    """Index of the ``}`` closing the ``{`` at ``s[i]`` (or ``len(s)``)."""
    depth = 0
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2  # escaped character (\{ or \})
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return len(s)


def _bib_read_value(s: str, i: int) -> tuple[str, int]:
    """Read a field value starting at ``s[i]``; return ``(raw, end)``."""
    if i >= len(s):
        return "", i
    if s[i] == "{":
        j = _bib_matching_brace(s, i)
        return s[i + 1 : j], j + 1
    if s[i] == '"':
        depth = 0
        for j in range(i + 1, len(s)):
            c = s[j]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            elif c == '"' and depth == 0 and s[j - 1] != "\\":
                return s[i + 1 : j], j + 1
        return s[i + 1 :], len(s)
    m = re.match(r"[^,}\n]*", s[i:])
    return m.group(0).strip(), i + m.end()


def _bib_clean(value: str) -> str:
    """Remove BibTeX braces, common escapes and extra whitespace."""
    value = value.replace("\\{", "").replace("\\}", "")
    value = value.replace("\\&", "&").replace("\\%", "%").replace("\\_", "_")
    value = re.sub(r"[{}]", "", value)
    return re.sub(r"\s+", " ", value).strip()


def _bib_first_author_family(raw_authors: str) -> str:
    """
    Family name of the first author of a BibTeX ``author`` field.

    Handles ``Family, Given``, ``Given Family`` and corporate authors
    fully wrapped in braces (``{World Health Organization}``).
    """
    first = re.split(r"\s+and\s+", raw_authors.strip(), maxsplit=1)[0].strip()
    if not first:
        return ""
    if first.startswith("{") and _bib_matching_brace(first, 0) == len(first) - 1:
        return _bib_clean(first)
    first = _bib_clean(first)
    if "," in first:
        return first.split(",")[0].strip()
    parts = first.split()
    return parts[-1] if parts else ""


def _clean_doi(doi: str) -> str:
    """Strip ``doi:`` / ``https://doi.org/`` prefixes from a DOI."""
    doi = doi.strip()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.I)
    return unquote(doi).strip()


def parse_bibtex(content: str) -> list[dict]:
    """
    Parse BibTeX content into article dicts.

    A small brace-aware parser (no dependency): handles nested braces in
    values (``{The {RNA}-seq landscape}``), quoted values, bare values
    (``year = 2021``) and does not confuse ``booktitle`` with ``title``.

    Args:
        content: Text of a ``.bib`` file.

    Returns:
        List of dicts ``{title, full_title, doi, pmid, author, year,
        journal}`` (``title`` is the output filename base).
    """
    articles: list[dict] = []
    for m in re.finditer(r"@\s*(\w+)\s*\{", content):
        if m.group(1).lower() in _BIB_SKIP_TYPES:
            continue
        start = m.end() - 1
        body = content[start + 1 : _bib_matching_brace(content, start)]
        # Skip the citation key
        comma = body.find(",")
        pos = comma + 1 if comma >= 0 else len(body)
        fields: dict[str, str] = {}
        while pos < len(body):
            fm = _BIB_FIELD_RE.match(body, pos)
            if not fm:
                break
            raw, pos = _bib_read_value(body, fm.end())
            fields.setdefault(fm.group(1).lower(), raw)

        n = len(articles) + 1
        full_title = _bib_clean(fields.get("title", "")) or f"Untitled_{n}"
        author = _bib_first_author_family(fields.get("author", ""))
        ym = re.search(r"\d{4}", fields.get("year", "") or fields.get("date", ""))
        year = ym.group(0) if ym else ""
        doi = _clean_doi(_bib_clean(fields.get("doi", ""))) or None
        pm = re.search(r"\d+", fields.get("pmid", ""))
        journal = _bib_clean(
            fields.get("journal", "") or fields.get("journaltitle", "")
        )
        articles.append(
            {
                "title": format_filename(author, year, full_title[:50]),
                "full_title": full_title[:300],
                "doi": doi,
                "pmid": pm.group(0) if pm else None,
                "author": author,
                "year": year,
                "journal": journal,
            }
        )
    return articles


def assign_unique_names(articles: list[dict]) -> int:
    """
    Make filenames unique within a batch of articles.

    PDFs are named ``Author_et_al_YEAR.pdf``: two articles by the same
    first author published the same year produce the same name, and the
    second would wrongly be skipped as "already downloaded". This function
    appends an ``a``/``b``/``c``… suffix (academic convention: 2021a, 2021b)
    to colliding articles.

    Assignment order is stable (sorted by DOI then full title),
    independent of article arrival order: re-running the same batch
    produces the same names, which preserves resuming ("already
    downloaded").

    Args:
        articles: List of article dicts; the ``"title"`` key is modified
            in place for colliding articles.

    Returns:
        Number of renamed articles.
    """
    groups: dict[str, list[dict]] = {}
    for article in articles:
        groups.setdefault(article["title"], []).append(article)

    renamed = 0
    for base, lst in groups.items():
        if len(lst) < 2:
            continue
        sorted_group = sorted(
            lst, key=lambda a: (a.get("doi") or "", a.get("full_title") or "")
        )
        for i, article in enumerate(sorted_group):
            suffix = chr(ord("a") + i) if i < 26 else f"_{i + 1}"
            article["title"] = f"{base}{suffix}"
            renamed += 1
    return renamed


def write_manifest(
    output_folder: str | Path, article: dict, title_base: str
) -> None:
    """
    Record a successful download in ``manifest.json``.

    The manifest (DOI → file) is then used to automatically link
    PDFs to Zotero entries with the separate ``link_zotero`` companion
    script (provided separately).

    Args:
        output_folder: Folder where PDFs are saved.
        article: Article dict (keys ``doi``, ``pmid``, ``full_title``).
        title_base: Filename base (no extension, a/b/c suffixes
            already applied where relevant).
    """
    doi = (article.get("doi") or "").strip().lower()
    if not doi:
        return
    path = Path(output_folder) / "manifest.json"
    try:
        data = (
            json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        )
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data[doi] = {
        "file_path": sanitize_filename(f"{title_base}.pdf"),
        "title": article.get("full_title") or title_base,
        "pmid": article.get("pmid"),
        "date": datetime.now().isoformat(timespec="seconds"),
    }
    try:
        path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass
