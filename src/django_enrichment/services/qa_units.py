# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Supported units, their dimensions (named by canonical unit), and exact conversion factors."""

import re
from decimal import ROUND_HALF_EVEN, Decimal, DecimalException, localcontext

_UNITS = {
    alias: (canonical, Decimal(factor))
    for canonical, aliases in {
        "w": {"w": "1", "kw": "1000"},
        "wh": {"wh": "1", "kwh": "1000"},
        "v": {"v": "1"},
        "ah": {"ah": "1", "mah": "0.001"},
        "mm": {"mm": "1", "cm": "10", "m": "1000", "in": "25.4", "inch": "25.4", '"': "25.4"},
        "km": {"km": "1", "mi": "1.609344", "mile": "1.609344", "miles": "1.609344"},
        "km/h": {"km/h": "1", "kph": "1", "mph": "1.609344"},
        "kg": {"kg": "1", "g": "0.001", "lb": "0.45359237", "lbs": "0.45359237"},
    }.items()
    for alias, factor in aliases.items()
}
UNIT_PATTERN = "|".join(re.escape(unit) for unit in sorted(_UNITS, key=len, reverse=True))
Unit = tuple[str, Decimal]


def unit_of(raw: object) -> Unit | None:
    return _UNITS.get(raw.strip().casefold()) if isinstance(raw, str) else None


def matches(claim: Decimal, unit: Unit, evidence: Decimal, source_unit: Unit, *, exact: bool) -> bool:
    if unit == source_unit:
        return claim == evidence
    if unit[0] != source_unit[0]:
        return False
    places = claim.as_tuple().exponent
    try:
        with localcontext() as context:
            context.prec = max(28, len(claim.as_tuple().digits) + len(evidence.as_tuple().digits) + 20)
            scaled = evidence * source_unit[1]
            if exact:
                return scaled == claim * unit[1]
            quantum = Decimal(1).scaleb(places)
            return (scaled / unit[1]).quantize(quantum, rounding=ROUND_HALF_EVEN) == claim
    except DecimalException:
        return False
