"""
Tie-breakers for choices esmporium leaves ambiguous

Both are pydantic models because esmporium stores rankers by import path, so these
must stay importable as `local.ranking.<name>`.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from esmporium.requirements import CatalogueEntry
from pydantic import BaseModel, ConfigDict


class TimeMeanFirst(BaseModel):
    """
    Rank CMIP7's time-mean branding (`tavg-...`) before any other

    CMIP7 publishes several monthly datasets of one variable for one run, told apart
    only by branding: for tas, the monthly mean (`tavg-h2m-hxy-u`) and the monthly
    means of the daily maximum and minimum (`tmaxavg-...`, `tminavg-...`). Found
    2026-12-21: ACCESS-ESM1-6 was ambiguous in ECS, TCR and TCRE for exactly this.
    Every analysis here wants the mean.

    A ranker, not a filter, so it never drops a candidate: CMIP5 and CMIP6 datasets
    (whose `processing_id` is not a branding) all rank equally and are left alone.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    @property
    def facets_read(self) -> frozenset[str]:
        """The facet this reads"""
        return frozenset({"processing_id"})

    def rank(self, candidates: Sequence[CatalogueEntry]) -> list[int]:
        """Rank `tavg-...` first"""
        return [
            0 if (each.processing_id or "").startswith("tavg-") else 1
            for each in candidates
        ]

    def describe(self) -> str:
        """Say what this ranks by"""
        return "CMIP7 time-mean branding (tavg-) first"


_INDEX = re.compile(r"\d+")


def _variant_key(variant_label: str) -> tuple[int, ...]:
    """`r10i1p1f1` -> (10, 1, 1, 1), so r2 sorts before r10"""
    return tuple(int(n) for n in _INDEX.findall(variant_label))


class LowestVariantFirst(BaseModel):
    """
    Break a tie between aux candidates by taking the lowest variant

    Found 2026-12-21: MIROC6's `r10i1p1f1` in ssp370 has no `areacella` of its own,
    and the `areacella` of r1, r2 and r3 tied under every other ranking. Even an
    optional aux which ties makes the whole group ambiguous. They are the same model
    grid, so any one is right; the lowest variant is a stable choice.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    def rank(
        self, data: CatalogueEntry, candidates: Sequence[CatalogueEntry]
    ) -> list[int]:
        """Rank candidates by variant, lowest first, then by experiment"""
        order = sorted(
            range(len(candidates)),
            key=lambda i: (
                _variant_key(candidates[i].variant_label),
                candidates[i].experiment,
            ),
        )
        ranks = [0] * len(candidates)
        for position, index in enumerate(order):
            ranks[index] = position
        return ranks

    def describe(self) -> str:
        """Say what this ranks by"""
        return "lowest variant first"
