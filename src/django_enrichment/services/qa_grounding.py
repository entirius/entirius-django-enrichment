# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Variant-scoped grounding of quantities, age ranges and typed identifiers."""

import functools
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from html import unescape

from django.conf import settings
from django.utils.module_loading import import_string

from django_enrichment.models import ContentProposal
from django_enrichment.services import proposal_scope, qa_numbers, qa_units

NO_EVIDENCE = "NO_EVIDENCE"
_NUMBER = r"[+\-−]?(?:(?:\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?|[.,]\d+)(?:e[+-]?\d{1,3})?"
_SEPARATOR = r"\s*(?:[-–—]|\bto\b)\s*"
_QUANTITY = re.compile(
    rf"(?<![\w.,])(?:(?P<start>{_NUMBER}){_SEPARATOR})?(?P<number>{_NUMBER})\s*"
    rf"(?P<unit>{qa_units.UNIT_PATTERN})(?!\w|/(?!\s*\d))",
    re.IGNORECASE,
)
_AGE_RANGE = re.compile(rf"(?<![\w.,])(?P<start>\d+){_SEPARATOR}(?P<end>\d+)\s*(?:years?|yrs?)\b", re.IGNORECASE)
_MARKUP = re.compile(r"<[^>]*>")
_BARE_NUMBER = re.compile(_NUMBER, re.IGNORECASE)
_TEXT_NUMBER = re.compile(rf"(?<![\w.,]){_NUMBER}(?!\w|[.,]\d)", re.IGNORECASE)


@dataclass(frozen=True)
class IdentifierToken:
    text: str
    start: int
    end: int
    parts: tuple[str, ...] = ()


def _identifier_pattern() -> re.Pattern | None:
    patterns = tuple(getattr(settings, "ENRICHMENT_GROUNDING_IDENTIFIERS", ()) or ())
    return _compile_identifiers(patterns) if patterns else None


@functools.lru_cache(maxsize=8)
def _compile_identifiers(patterns: tuple[str, ...]) -> re.Pattern:
    alternatives = "|".join(f"(?:{pattern})" for pattern in patterns)
    return re.compile(rf"(?<![\w.,])(?:{alternatives})(?!\w|[.,]\d)")


def identifiers(text: str) -> Iterator[IdentifierToken]:
    """Whole tokens matching `ENRICHMENT_GROUNDING_IDENTIFIERS` (default none), outside any unit quantity.

    A pattern's named groups become the token's `parts`, each grounded on its own as well.
    """
    pattern = _identifier_pattern()
    if pattern is None:
        return
    quantities = [match.span() for match in _QUANTITY.finditer(text)]
    for match in pattern.finditer(text):
        if any(start <= match.start() < end for start, end in quantities):
            continue
        parts = tuple(part for part in match.groupdict().values() if part)
        yield IdentifierToken(match.group(), match.start(), match.end(), parts)


@dataclass(frozen=True)
class Claim:
    kind: str
    value: tuple
    label: str

    @property
    def dimension(self) -> str:
        if self.kind in ("quantity", "quantity range"):
            return self.value[-1][0]
        return self.kind

    def matches(self, evidence: "Claim", *, exact: bool = False) -> bool:
        if self.kind != evidence.kind:
            return False
        if self.kind not in ("quantity", "quantity range"):
            return self.value == evidence.value
        return all(
            qa_units.matches(number, self.value[-1], source_number, evidence.value[-1], exact=exact)
            for number, source_number in zip(self.value[:-1], evidence.value[:-1], strict=True)
        )


@dataclass(frozen=True)
class Decision:
    verdict: str
    unmatched: tuple[Claim, ...] = ()
    evidence_count: int = 0
    covered_numbers: frozenset[str] = frozenset()

    def warnings(self) -> list[dict]:
        return [
            {
                "code": NO_EVIDENCE,
                "message": f"No matching source excerpt for this variant's {claim.kind}: {claim.label}. Review manually.",
            }
            for claim in self.unmatched
        ]


def enabled(proposal: ContentProposal) -> bool:
    module = proposal.target_module
    sources = getattr(settings, "ENRICHMENT_GROUNDING_SOURCES", {})
    channels = getattr(settings, "ENRICHMENT_GROUNDING_CHANNELS", {})
    return module in sources and (module not in channels or proposal_scope.channel_of(proposal) in channels[module])


def mode() -> str:
    return "report" if getattr(settings, "ENRICHMENT_GROUNDING_MODE", "enforce") == "report" else "enforce"


def field_of(proposal: ContentProposal) -> str:
    return str((proposal.target_locator or {}).get("feature_idx") or "")


def _records(proposal: ContentProposal, field: str) -> Iterator[dict]:
    provider = import_string(settings.ENRICHMENT_GROUNDING_SOURCES[proposal.target_module])
    channel = proposal_scope.channel_of(proposal)
    for record in provider(proposal):
        if (
            isinstance(record, dict)
            and record.get("subject_ref") == proposal.subject_ref
            and record.get("channel") == channel
            and str(record.get("source_ref") or "").strip()
            and isinstance(record.get("excerpt"), str)
            and (record["excerpt"].strip() or isinstance(record.get("quantities"), list))
            and (not field or record.get("field") == field)
        ):
            yield record


def _number(text: str) -> Decimal:
    return Decimal("".join(text.split()).replace(",", ".").replace("−", "-"))


def _bare_number(raw: object) -> Decimal | None:
    if type(raw) not in (str, int, float, Decimal):
        return None
    try:
        text = str(raw).strip()
    except ValueError:
        return None
    return _number(text) if _BARE_NUMBER.fullmatch(text) else None


def _plain(text: str) -> str:
    return unescape(_MARKUP.sub(" ", text))


def _claims(text: str) -> Iterator[Claim]:
    text = _plain(text)
    quantities = list(_QUANTITY.finditer(text))
    for match in quantities:
        number, unit = _number(match["number"]), qa_units.unit_of(match["unit"])
        if match["start"] is not None:
            yield Claim("quantity range", (_number(match["start"]), number, unit), match.group())
        else:
            yield Claim("quantity", (number, unit), match.group())
    for match in _AGE_RANGE.finditer(text):
        yield Claim("age range", (int(match["start"]), int(match["end"])), match.group())
    for token in identifiers(text):
        yield Claim("identifier", (token.text.upper(),), token.text)


def _typed_quantities(quantities: object) -> Iterator[Claim]:
    if not isinstance(quantities, list):
        return
    for quantity in quantities:
        if not isinstance(quantity, dict):
            continue
        unit = qa_units.unit_of(quantity.get("unit"))
        number = _bare_number(quantity.get("value"))
        if unit is not None and number is not None:
            yield Claim("quantity", (number, unit), "")


def _field_unit(field: str) -> str | None:
    return getattr(settings, "ENRICHMENT_GROUNDING_UNITS", {}).get(field) if field else None


def _excerpt_claims(excerpt: str) -> Iterator[Claim]:
    yield from _claims(excerpt)
    for token in identifiers(_plain(excerpt)):
        for part in token.parts:
            yield Claim("identifier", (part.upper(),), part)


def _bare_evidence(excerpt: str, claims: list[Claim]) -> Iterator[Decimal]:
    for claim in claims:
        if claim.kind in ("quantity", "quantity range"):
            yield from claim.value[:-1]
    text = _plain(excerpt).split(":", 1)[-1]
    starts = {token.start for token in identifiers(text)}
    for match in _TEXT_NUMBER.finditer(text):
        if match.start() not in starts:
            yield _number(match.group())


def _source_claims(record: dict, field: str) -> Iterator[Claim]:
    excerpt = record["excerpt"]
    quantities = list(_typed_quantities(record.get("quantities")))
    claims = [*_excerpt_claims(excerpt), *quantities]
    yield from claims
    record_field = record.get("field")
    if not isinstance(record_field, str) or not record_field:
        return
    if unit := qa_units.unit_of(_field_unit(record_field)):
        if (number := _bare_number(_plain(excerpt).split(":", 1)[-1])) is not None:
            yield Claim("quantity", (number, unit), "")
    elif field and not _field_unit(record_field):
        for number in _bare_evidence(excerpt, claims):
            yield Claim("bare number", (number,), "")


def _feature_set_decision(value: dict, records: list[dict]) -> Decision:
    key = value.get("featureset_idx")
    records = [record for record in records if record["excerpt"].strip()]
    grounded = {record["featureset_idx"] for record in records if record.get("featureset_idx")}
    if key and grounded == {key}:
        return Decision("grounded", evidence_count=len(records))
    return Decision(NO_EVIDENCE, (Claim("feature set", (), str(key or "(missing)")),), len(records))


def _structured_claims(value: dict, unit: str | None) -> Iterator[Claim]:
    raw = value.get("value")
    number = _bare_number(raw)
    if number is None:
        if isinstance(raw, str):
            claims = list(_claims(raw))
            yield from claims or _claims(f"{raw} {unit}" if unit else "")
        return
    label = str(raw)
    if unit is None:
        yield Claim("bare number", (number,), label)
    elif typed_unit := qa_units.unit_of(unit):
        yield Claim("quantity", (number, typed_unit), f"{label} {unit}")
    else:
        yield Claim("typed value", (), f"{label} {unit}")


def _proposal_claims(value: dict, field: str) -> Iterator[Claim]:
    text = value.get("text") if isinstance(value.get("text"), str) else ""
    yield from _claims(text)
    yield from _structured_claims(value, value.get("unit") or _field_unit(field))


def _missing_expected(claims: list[Claim], value: dict, field: str) -> Claim | None:
    unit = _field_unit(field)
    label = str(value.get("text") or value.get("value") or "(missing)")
    if unit in ("year", "years"):
        if not any(claim.kind == "age range" for claim in claims):
            return Claim("age range", (), label)
    elif unit and not claims:
        return Claim("typed value", (), label)
    return None


def _grounded(claim: Claim, available: list[Claim], field: str) -> bool:
    matching = next((source for source in available if claim.matches(source)), None)
    if matching is None:
        return False
    if not field or claim.kind in ("identifier", "bare number"):
        return True
    return all(source.dimension != claim.dimension or matching.matches(source, exact=True) for source in available)


def evaluate(proposal: ContentProposal, value: dict, children: Iterator[tuple[str, str]]) -> Decision:
    """Evaluate the current value and count the exact-scope source records."""
    if not enabled(proposal):
        return Decision("not_enabled")
    if proposal.target_kind == "feature_set":
        return _feature_set_decision(value, list(_records(proposal, "")))
    field = field_of(proposal)
    claims = [*_proposal_claims(value, field), *(claim for _, child in children for claim in _claims(child))]
    records = list(_records(proposal, field))
    available = [claim for record in records for claim in _source_claims(record, field)]
    unmatched = tuple(claim for claim in claims if not _grounded(claim, available, field))
    if missing := _missing_expected(claims, value, field):
        unmatched = (*unmatched, missing)
    covered = frozenset(number for claim in claims for number in qa_numbers.values_in(claim.label))
    return Decision(NO_EVIDENCE if unmatched else "grounded", unmatched, len(records), covered)
