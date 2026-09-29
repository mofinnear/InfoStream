"""Shared, explainable text-matching rules for InfoStream imports.

English terms are matched as whole tokens/phrases so short words such as
"war" and "ai" do not silently match unrelated words. Chinese terms remain
substring matches because they are not whitespace-delimited.
"""

from __future__ import annotations

import re
from collections.abc import Iterable


def contains_term(text: object, term: str) -> bool:
    """Match Chinese phrases by substring and English terms on token boundaries."""
    value = str(text or "").casefold()
    needle = str(term or "").casefold().strip()
    if not value or not needle:
        return False
    if any(ord(char) > 127 for char in needle):
        return needle in value

    phrase_pattern = r"\s+".join(re.escape(part) for part in needle.split())
    return re.search(rf"(?<![a-z0-9]){phrase_pattern}(?![a-z0-9])", value) is not None


def contains_any(text: object, terms: Iterable[str]) -> bool:
    return any(contains_term(text, term) for term in terms)


def is_blocked(
    text: object,
    source: str = "app",
    *,
    block_terms: dict[str, Iterable[str]] | None = None,
    source_terms: dict[str, dict[str, Iterable[str]]] | None = None,
) -> bool:
    """Apply the common and optional source-specific exclusion rules.

    Configured terms are split into Chinese substring terms and English
    token-boundary terms. Keeping this decision in one function ensures the
    UI import endpoint and all collectors use identical matching semantics.
    """
    if block_terms is None or source_terms is None:
        # Keep the public default policy in JSON rather than duplicating a
        # second mutable term list in the matching implementation.
        from infostream.config import load_config

        configured = load_config().get("filters", {})
        default_block_terms = configured.get("block_terms", {})
        default_source_terms = configured.get("source_terms", {})
    else:
        default_block_terms = {}
        default_source_terms = {}
    common = block_terms if block_terms is not None else default_block_terms
    per_source = source_terms if source_terms is not None else default_source_terms
    terms = list(common.get("zh", ())) + list(common.get("en", ()))
    extra = per_source.get(source, {})
    terms.extend(extra.get("zh", ()))
    terms.extend(extra.get("en", ()))
    return contains_any(text, terms)
