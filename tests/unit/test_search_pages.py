"""A page whose file lists an index will not give is skipped, not fatal"""

from __future__ import annotations

from types import SimpleNamespace

from esmporium.search import CouldNotGetSearchResponseError

from local import esgf
from local.database import open_engine


def test_a_failed_page_marks_the_search_incomplete(tmp_path, monkeypatch):
    saved = []

    def build(session, **_kwargs):
        def save(facade, parsed):
            if facade == "ornl":
                raise CouldNotGetSearchResponseError(("esgf-node.ornl.gov", "solr"))
            saved.append(parsed)

        return save

    def fake_search(requirement, selector, *, processor_factory, **_kwargs):
        with processor_factory() as processor:
            processor("ornl", ("doc1", "doc2"))
            processor("ceda", ("doc3",))
        return [
            SimpleNamespace(
                project="CMIP6",
                roles=("x",),
                answered=True,
                outcome=SimpleNamespace(parsed_docs={"ceda": ("doc3",)}),
            )
        ]

    monkeypatch.setattr(esgf, "build_result_processor_with_file_access", build)
    monkeypatch.setattr(esgf, "search", fake_search)
    monkeypatch.setattr(esgf, "search_selector", lambda engine: None)

    report = esgf.search_requirement(
        open_engine(tmp_path / "db.sqlite"),
        SimpleNamespace(name="tcre"),
        client=None,
        observer=None,
    )

    assert saved == [("doc3",)]
    assert not report.complete
    assert report.unanswered[0].startswith("a page of results not saved")
