#!/usr/bin/env python3
"""Country parsing and deterministic ordering for Binance<>Youappi reports."""

import json
import os
import re
from pathlib import Path

# Historical countries keep their established presentation order. Countries not
# listed here are still accepted and sort alphabetically after these entries.
PREFERRED_COUNTRY_ORDER = ("BD", "PK", "AR", "BR", "CO", "IN", "MX", "PE", "TR", "UAE")

# ISO 3166-1 alpha-2 codes (plus the existing business code UAE). A fixed
# registry makes audit replay independent of machine-installed locale data.
ISO_ALPHA2 = frozenset("""
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ
CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR
GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO
JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS
MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU
RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ
UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split())
SUPPORTED_COUNTRIES = ISO_ALPHA2 | {"UAE"}

LEGACY_COUNTRY_PATTERN = re.compile(r"(?:^|[^A-Z0-9])CTV[_\- ]+([A-Z]{2,3})(?=[_\- ]|$)", re.IGNORECASE)
EVERGREEN_COUNTRY_PATTERN = re.compile(
    r"^([A-Z]{2,3})_(?:LATAM|SOUTHASIA|MENA|TURKEY|APAC)_Youappi_All_Prospecting_FT_CTVEvergreen_\d{8}$",
    re.IGNORECASE,
)


def validate_country_decisions(audit):
    """Reject invalid entries, including decisions not used by this run."""
    if not isinstance(audit, dict) or audit.get("status") != "passed" or audit.get("version") != 1:
        raise ValueError("country decision audit is not passing")
    decisions = audit.get("decisions")
    if not isinstance(decisions, dict):
        raise ValueError("country decision audit must contain a decisions object")
    for campaign, decision in decisions.items():
        if not isinstance(campaign, str) or not campaign or not isinstance(decision, dict):
            raise ValueError("invalid campaign in country decision audit")
        country = decision.get("country")
        evidence = decision.get("evidence")
        tokens = re.findall(r"[A-Z0-9]+", campaign.upper())
        if (not isinstance(country, str) or country not in SUPPORTED_COUNTRIES
                or country not in tokens or not isinstance(evidence, str) or not evidence.strip()):
            raise ValueError(f"invalid or unsupported country decision for campaign {campaign!r}")
    return decisions


def extract_country(campaign):
    """Return one normalized country token from a reviewed campaign format."""
    value = str(campaign)
    matches = {match.upper() for match in LEGACY_COUNTRY_PATTERN.findall(value)}
    evergreen = EVERGREEN_COUNTRY_PATTERN.fullmatch(value)
    if evergreen:
        matches.add(evergreen.group(1).upper())
    if len(matches) == 1:
        return matches.pop()
    if matches:
        raise ValueError(f"ambiguous country tokens in campaign {campaign!r}: {sorted(matches)}")

    # The agent reviews new names before the report runs; every downstream
    # process replays the same invocation-scoped decision.
    decisions_path = os.environ.get("BINANCE_COUNTRY_DECISIONS")
    if decisions_path:
        decisions = validate_country_decisions(json.loads(Path(decisions_path).read_text(encoding="utf-8")))
        if value in decisions:
            return decisions[value]["country"]
    raise ValueError(
        f"cannot derive exactly one country from reviewed campaign formats in campaign {campaign!r}; "
        f"found {sorted(matches)}; provide an evidence-backed invocation country decision"
    )


def country_sort_key(country):
    normalized = str(country).upper()
    try:
        return (0, PREFERRED_COUNTRY_ORDER.index(normalized))
    except ValueError:
        return (1, normalized)


def ordered_countries(countries):
    return sorted({str(country).upper() for country in countries}, key=country_sort_key)
