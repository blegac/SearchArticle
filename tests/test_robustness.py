"""
Regression tests for the robustness fixes:

- BibTeX parsing (booktitle vs title, nested braces, bare values),
- DOI / PubMed links accepted as input,
- DOI percent-encoding in URLs,
- anti-bot detection without false positives,
- PDF-link ranking (citation_pdf_url first, supplements last),
- title search with an unknown author,
- a single CrossRef request per DOI (cache) with the user's mailto,
- atomic PDF writes.

Run with:  python -m unittest discover -s tests
(from the project root)
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
)

from searcharticle import downloaders, metadata, network  # noqa: E402
from searcharticle.config import AppConfig, SessionState  # noqa: E402
from searcharticle.utils import (  # noqa: E402
    detect_type,
    is_supplement_url,
    parse_bibtex,
    quote_doi,
)


def _resp(status=200, json_data=None, content=b"", text=""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = json_data or {}
    r.content = content
    r.text = text
    return r


class TestParseBibtex(unittest.TestCase):
    def test_booktitle_is_not_taken_as_title(self):
        bib = """@inproceedings{k,
          booktitle = {Proceedings of Things},
          title = {The real title},
          author = {Doe, John},
          year = {2021}
        }"""
        (a,) = parse_bibtex(bib)
        self.assertEqual(a["full_title"], "The real title")

    def test_nested_braces_and_bare_year(self):
        bib = """@article{k,
          title = {The {RNA}-seq landscape of {microglia}},
          author = {Doe, John and Roe, Richard},
          year = 2021,
          doi = {10.1000/abc}
        }"""
        (a,) = parse_bibtex(bib)
        self.assertEqual(a["full_title"], "The RNA-seq landscape of microglia")
        self.assertEqual(a["year"], "2021")
        self.assertEqual(a["author"], "Doe")
        self.assertEqual(a["title"], "Doe_et_al_2021")
        self.assertEqual(a["doi"], "10.1000/abc")

    def test_given_family_order_and_quoted_values(self):
        (a,) = parse_bibtex('@article{k, author="John Smith and A. B", title="T", year="1999"}')
        self.assertEqual(a["author"], "Smith")
        self.assertEqual(a["year"], "1999")

    def test_corporate_author_kept_whole(self):
        (a,) = parse_bibtex("@article{k, author = {{World Health Organization}}, title={T}}")
        self.assertEqual(a["author"], "World Health Organization")

    def test_doi_url_prefix_is_stripped(self):
        (a,) = parse_bibtex("@article{k, title={T}, doi={https://doi.org/10.1/X}}")
        self.assertEqual(a["doi"], "10.1/X")

    def test_comment_and_string_entries_are_skipped(self):
        bib = "@comment{ignored}\n@string{j = {J}}\n@article{k, title={Kept}}"
        arts = parse_bibtex(bib)
        self.assertEqual([a["full_title"] for a in arts], ["Kept"])


class TestDetectType(unittest.TestCase):
    def test_doi_links(self):
        for url in (
            "https://doi.org/10.1038/s41586-020-2649-2",
            "http://dx.doi.org/10.1038/s41586-020-2649-2",
        ):
            self.assertEqual(detect_type(url), ("doi", "10.1038/s41586-020-2649-2"))

    def test_pubmed_link(self):
        self.assertEqual(
            detect_type("https://pubmed.ncbi.nlm.nih.gov/31234567/"), ("pmid", "31234567")
        )

    def test_existing_formats_unchanged(self):
        self.assertEqual(detect_type("doi:10.1/x"), ("doi", "10.1/x"))
        self.assertEqual(detect_type("12345678"), ("pmid", "12345678"))
        self.assertEqual(detect_type("hello"), ("unknown", "hello"))


class TestQuoteDoi(unittest.TestCase):
    def test_sici_doi_is_encoded(self):
        q = quote_doi("10.1002/(SICI)1097-4636(199601)30:1<1::AID-JBM1>3.0.CO;2-#")
        for ch in "<>;#":
            self.assertNotIn(ch, q)
        self.assertTrue(q.startswith("10.1002/"))


class TestAntibot(unittest.TestCase):
    def test_recaptcha_script_is_not_a_challenge(self):
        html = '<script src="https://www.google.com/recaptcha/api.js"></script>'
        self.assertFalse(downloaders._is_antibot_page(html))

    def test_cloudflare_challenge_detected(self):
        html = "<html><title>Just a moment...</title><div id='cf-chl-widget'></div>"
        self.assertTrue(downloaders._is_antibot_page(html))


class TestPdfLinkRanking(unittest.TestCase):
    def test_citation_pdf_url_first_supplements_last(self):
        html = (
            '<a href="/doi/suppl/10.1/x/suppl_file/mmc1.pdf">SI</a>'
            '<a href="/other/article.pdf">PDF</a>'
            '<meta content="https://pub.org/x.pdf" name="citation_pdf_url">'
        )
        links = downloaders._extract_pdf_links(html)
        self.assertEqual(links[0], "https://pub.org/x.pdf")
        self.assertTrue(is_supplement_url(links[-1]))

    def test_relative_and_escaped_urls(self):
        self.assertEqual(
            downloaders._absolute_url("pdf/a.pdf?x=1&amp;y=2", "https://pub.org/art/1"),
            "https://pub.org/art/pdf/a.pdf?x=1&y=2",
        )


class TestTitleSearchUnknownAuthor(unittest.TestCase):
    def test_search_runs_without_author(self):
        found = [{"doi": "10.1/x", "title": "A long enough article title", "journal": ""}]
        with patch.object(metadata, "find_doi_by_title", return_value=found) as m:
            doi = downloaders._doi_by_title(
                {"full_title": "A long enough article title", "author": ""}
            )
        self.assertEqual(doi, "10.1/x")
        self.assertEqual(m.call_args.kwargs["author"], "")


class TestCrossrefCache(unittest.TestCase):
    def setUp(self):
        metadata._crossref_cache.clear()
        network.set_contact_email("me@uni.edu")
        self.addCleanup(network.set_contact_email, "")
        self.addCleanup(metadata._crossref_cache.clear)

    def test_one_request_per_doi_with_mailto(self):
        msg = {
            "author": [{"family": "Doe"}],
            "published": {"date-parts": [[2020]]},
            "title": ["T"],
            "link": [{"URL": "https://pub.org/x.pdf", "content-type": "application/pdf"}],
            "resource": {"primary": {"URL": "https://pub.org/x"}},
        }
        with patch.object(
            metadata, "make_request", return_value=_resp(json_data={"message": msg})
        ) as m:
            meta = metadata.resolve_doi_crossref("10.1/X")
            pdfs = metadata.pdf_urls_crossref("10.1/x")
            page = metadata.publisher_url_crossref("10.1/x")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(meta["author"], "Doe")
        self.assertEqual(pdfs, ["https://pub.org/x.pdf"])
        self.assertEqual(page, "https://pub.org/x")
        kw = m.call_args.kwargs
        self.assertEqual(kw["params"], {"mailto": "me@uni.edu"})
        self.assertIn("mailto:me@uni.edu", kw["headers"]["User-Agent"])

    def test_failures_are_not_cached(self):
        with patch.object(metadata, "make_request", return_value=_resp(status=503)):
            self.assertIsNone(metadata.crossref_work("10.1/y"))
        self.assertNotIn("10.1/y", metadata._crossref_cache)


class TestDownloads(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = SessionState(AppConfig(email="a+b@uni.edu", output_folder=self._tmp.name))
        self.addCleanup(network.set_contact_email, "")

    def test_save_pdf_is_atomic(self):
        downloaders.save_pdf(self.state, b"%PDF" + b"x" * 20000, "Doe_2020")
        files = sorted(p.name for p in Path(self._tmp.name).iterdir())
        self.assertEqual(files, ["Doe_2020.pdf"])

    def test_unpaywall_encodes_doi_and_email(self):
        self.state.diag["unpaywall"] = True
        with patch.object(
            downloaders, "make_request", return_value=_resp(json_data={})
        ) as m:
            downloaders.dl_unpaywall("10.1/a;b#c", "T", self.state)
        url = m.call_args.args[0]
        self.assertNotIn("#", url)
        self.assertNotIn("email=", url)
        self.assertEqual(m.call_args.kwargs["params"], {"email": "a+b@uni.edu"})


if __name__ == "__main__":
    unittest.main()
