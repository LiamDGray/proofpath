"""TDD tests for LiamDGray/proofpath#4:
- Deduplicate tracking-param URLs (utm_*, taid, ICID, __cf_chl_tk, amp;utm_*)
- Strip inline Markdown citation URLs before NLI claim judging
"""

from __future__ import annotations

from proofpath import claims as cl
from proofpath import ingest
from proofpath.search import canonical


def test_canonical_strips_utm_taid_icid_and_cf_tokens():
    u1 = (
        "https://www.popularmechanics.com/technology/a68076731/how-to-escape-our-simulation/"
        "?amp%3butm_campaign=trueanthemTWPOP&amp%3butm_medium=social&amp%3butm_source=twitter&taid=675c4c129e72f1000123ec8f"
    )
    u2 = (
        "https://www.popularmechanics.com/technology/a68076731/how-to-escape-our-simulation/"
        "?utm_content=link&utm_medium=website&utm_source=fark&ICID=ref_fark"
    )
    assert canonical(u1) == canonical(u2)
    assert canonical(u1) == "https://www.popularmechanics.com/technology/a68076731/how-to-escape-our-simulation/"

    cf = "https://example.org/paper.pdf?__cf_chl_tk=abc123&page=2"
    assert canonical(cf) == "https://example.org/paper.pdf?page=2"


def test_with_link_references_deduplicates_tracking_param_duplicates():
    text = (
        "See https://example.org/post?utm_source=twitter&taid=123 and "
        "https://example.org/post?utm_source=fark&ICID=ref_fark for details.\n"
    )
    doc = ingest.with_link_references(ingest.from_text(text, name="post.md", kind="markdown", markdown=True))
    assert len(doc.references) == 1
    assert doc.references[0].raw == "https://example.org/post"


def test_strip_markers_removes_inline_markdown_link_urls_and_empty_parens():
    md = (
        "Global prayer ([1](https://example.org/a?utm_source=x)) ([2](https://example.org/b?ICID=y)) "
        "and experiments at the LHC had no observable impact ([1](https://example.org/a?utm_source=x)).\n\n"
        "## References\n\n"
        "1. [Example A](https://example.org/a?utm_source=x)\n"
        "2. [Example B](https://example.org/b?ICID=y)\n"
    )
    doc = ingest.from_text(md, name="draft.md", kind="markdown", markdown=True)
    extracted = cl.extract(doc)
    assert extracted.claims
    for claim in extracted.claims:
        assert "https://" not in claim.text
        assert "((" not in claim.text
        assert "()" not in claim.text
        assert "Global prayer" in claim.text
