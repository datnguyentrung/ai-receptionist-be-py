"""Entity reference parsing utilities for domain lookup tools."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any


def normalize_vi(text: str) -> str:
    """Lowercase, strip accents, and collapse whitespace for deterministic matching."""
    text = text.lower().strip()
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d")
    return re.sub(r"\s+", " ", text)


@dataclass(frozen=True)
class ResolvedEntities:
    """Entities extracted from current message and recent history."""

    branch_refs: tuple[str, ...] = ()
    days: tuple[str, ...] = ()
    age: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


_BRANCH_NUM_RE = re.compile(r"\b(?:co so|chi nhanh|cs)\s*(?:so\s*)?(\d+)\b")
_COMPARE_BRANCH_NUMS_RE = re.compile(
    r"\b(?:co so|chi nhanh|cs)\s*(?:so\s*)?(\d+)\s*(?:va|voi|hay|&|,)\s*(?:co so|chi nhanh|cs)?\s*(?:so\s*)?(\d+)\b"
)
_AGE_RE = re.compile(r"\b(\d{1,2})\s*tuoi\b")


def resolve_entities(
    message: str, history: list[dict[str, Any]] | None = None
) -> ResolvedEntities:
    """Extract branch references, days, and age from message and recent history."""
    norm = normalize_vi(message)
    norm = norm.replace("diem tap", "co so")
    norm = re.sub(r"\bthu nhat\b", "1", norm)
    norm = re.sub(r"\bthu hai\b", "2", norm)
    branches: list[str] = []

    for m in _COMPARE_BRANCH_NUMS_RE.finditer(norm):
        for grp in (m.group(1), m.group(2)):
            ref = f"branch_{grp}"
            if ref not in branches:
                branches.append(ref)

    for m in _BRANCH_NUM_RE.finditer(norm):
        ref = f"branch_{m.group(1)}"
        if ref not in branches:
            branches.append(ref)

    # History fallback for anaphoric references ("cơ sở đó", "cơ sở lúc nãy")
    if (
        not branches
        and history
        and any(
            kw in norm for kw in ("co so do", "co so luc nay", "chi nhanh do", "o do")
        )
    ):
        for item in reversed(history[-4:]):
            h_norm = normalize_vi(str(item.get("content", "")))
            for m in _BRANCH_NUM_RE.finditer(h_norm):
                ref = f"branch_{m.group(1)}"
                if ref not in branches:
                    branches.append(ref)
            if branches:
                break

    days: list[str] = []
    for label, token in (
        ("thu 2", "MON"),
        ("thu 3", "TUE"),
        ("thu 4", "WED"),
        ("thu 5", "THU"),
        ("thu 6", "FRI"),
        ("thu 7", "SAT"),
        ("chu nhat", "SUN"),
        ("cuoi tuan", "WEEKEND"),
    ):
        if label in norm and token not in days:
            days.append(token)

    age_match = _AGE_RE.search(norm)
    age = int(age_match.group(1)) if age_match else None

    return ResolvedEntities(branch_refs=tuple(branches), days=tuple(days), age=age)


__all__ = [
    "ResolvedEntities",
    "normalize_vi",
    "resolve_entities",
]
