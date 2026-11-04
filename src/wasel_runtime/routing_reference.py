"""Local curated company reference and code-owned service selection; no model/I/O calls."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal
from difflib import SequenceMatcher, get_close_matches
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from wasel_core.domain.enums import ParcelService
from wasel_core.domain.geographic_resolution import (
    CompanyGeoArea,
    CompanyGeoAssignment,
    CompanyGeoSnapshot,
)
from wasel_core.domain.models import CanonicalOrderDraft
from wasel_core.domain.records import Record, Text
from wasel_core.geography.company_search import Area


class RoutingPolicy(Record):
    dual_service_group: Text
    # Deprecated test-policy input: accepted for old settings, never consulted.
    bulky_above_kg: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] | None = None
    candidate_limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 8


class RoutingAssignment(Record):
    reference: Text
    area: Text
    area_context: Text
    service: Literal["normal", "bulky"]
    branch_id: Text
    branch_name: Text
    route_id: Text
    route_name: Text
    source_row: Annotated[int, Field(strict=True, ge=2)]


class RoutingData(Record):
    version: Text
    status: Literal["owner_curated_test_reference"]
    source_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    source_sheet: Text
    coverage_complete: StrictBool
    policy: dict
    counts: dict[str, int]
    assignments: Annotated[tuple[RoutingAssignment, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def check_reference(self):
        if self.coverage_complete:
            raise ValueError("Curated test reference must remain partial")
        references = [item.reference for item in self.assignments]
        if len(references) != len(set(references)):
            raise ValueError("Duplicate routing source reference")
        if self.counts.get("retained_assignments") != len(self.assignments):
            raise ValueError("Routing assignment count does not match metadata")
        areas = {(item.area_context, item.area) for item in self.assignments}
        if self.counts.get("retained_areas") != len(areas):
            raise ValueError("Routing area count does not match metadata")
        return self


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).casefold()
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.translate(
        str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ـ": ""})
    )
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def name_variants(name: str) -> tuple[str, ...]:
    parts = re.split(r"\s+-\s+", name)
    # Optional written articles improve retrieval, not geographic authority.
    variants = [name, *parts]
    for part in parts:
        variants.append(re.sub(r"^(?:el|al)[ -]+", "", part, flags=re.IGNORECASE))
        if part.startswith("ال") and len(part) > 4:
            variants.append(part[2:])
    return tuple(dict.fromkeys(variants))


def folded_latin_vowels(phrase: str) -> str:
    """Fold only Latin tokens; callers still require whole area-variant equality."""
    return " ".join(
        re.sub(r"aou|ou", "o", word) if re.fullmatch(r"[a-z]+", word) else word
        for word in phrase.split()
    )


class RoutingReference:
    """Immutable startup data; fresh partial company snapshot for each supplied order.

    Candidate retrieval is a bounded local name search, not geographic evidence,
    verified aliases or a completeness guarantee. The geographic resolver still
    interprets text/links/evidence jointly and may return partial/unresolved data.
    """

    def __init__(self, data: RoutingData, policy: RoutingPolicy):
        self.data = data
        self.policy = policy
        groups = defaultdict(dict)
        aliases = defaultdict(set)
        for item in data.assignments:
            key = (item.area_context, item.area)
            if item.service in groups[key]:
                raise ValueError("More than one routing assignment for an area/service")
            groups[key][item.service] = item
            for variant in name_variants(item.area):
                alias = normalized(variant)
                if len(alias) >= 3:
                    aliases[alias].add(key)
        for (context, _), assignments in groups.items():
            if "normal" not in assignments:
                raise ValueError("Every curated area requires a normal assignment")
            if "bulky" in assignments and context != policy.dual_service_group:
                raise ValueError("Dual-service assignment outside configured test scope")
        self.groups = MappingProxyType(
            {key: MappingProxyType(value) for key, value in groups.items()}
        )
        self.aliases = MappingProxyType({key: frozenset(value) for key, value in aliases.items()})
        self.alias_names = tuple(sorted(aliases))
        folded_aliases = defaultdict(set)
        for alias, keys in self.aliases.items():
            folded = folded_latin_vowels(alias)
            if len(folded) >= 4:
                folded_aliases[folded].update(keys)
        self.folded_aliases = MappingProxyType(
            {key: frozenset(value) for key, value in folded_aliases.items()}
        )
        binding = json.dumps(
            {
                "data": data.model_dump(mode="json"),
                "policy": policy.model_dump(mode="json"),
                "service_selection": "explicit_parcel_service:v2",
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self.version = data.version + ":" + hashlib.sha256(binding.encode()).hexdigest()

    @classmethod
    def load(cls, path: Path, policy: RoutingPolicy):
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Routing reference exceeds the local input limit")
        return cls(RoutingData.model_validate_json(path.read_text(encoding="utf-8")), policy)

    def _candidates(self, text: str, *, include_context: bool = False):
        query = normalized(text)
        padded = " " + query + " "
        words = query.split()[:60]
        phrases = {
            " ".join(words[i : i + n])
            for i in range(len(words))
            for n in range(1, 5)
            if i + n <= len(words)
        }
        # Area identity outranks context. Context and route labels corroborate,
        # but cannot make a broad group suppress a specific fuzzy area candidate.
        covered = set()
        for alias in self.alias_names:
            if " " + alias + " " in padded:
                covered.update(alias.split())
        phrases = {p for p in phrases if not set(p.split()) <= covered}
        fuzzy = {}
        for phrase in sorted(phrases):
            # Whole folded variants support Dora/Daoura without allowing short
            # address words into edit-distance matching. Exact hits still lead.
            for key in self.folded_aliases.get(folded_latin_vowels(phrase), ()):
                fuzzy[key] = 1.0
            if len(phrase) < 5:
                continue
            for alias in get_close_matches(phrase, self.alias_names, n=3, cutoff=0.80):
                for key in self.aliases[alias]:
                    fuzzy[key] = max(
                        fuzzy.get(key, 0.0), SequenceMatcher(None, phrase, alias).ratio()
                    )
        hits = {}
        for key, services in self.groups.items():
            item = services["normal"]
            area_exact = max(
                (
                    len(a)
                    for a in map(normalized, name_variants(item.area))
                    if len(a) >= 3 and " " + a + " " in padded
                ),
                default=0,
            )
            area_fuzzy = fuzzy.get(key, 0.0)
            city = normalized(item.area_context)
            context = len(city) >= 3 and " " + city + " " in padded
            route = any(
                len(a) >= 3 and " " + a + " " in padded
                for part in re.split(r"\s*·\s*", item.route_name)
                for a in map(normalized, name_variants(part))
            )
            if area_exact or area_fuzzy >= 0.80 or route or (include_context and context):
                hits[key] = (
                    bool(area_exact),
                    area_fuzzy >= 0.80,
                    context,
                    route,
                    area_exact,
                    area_fuzzy,
                )
        return sorted(hits, key=lambda k: (tuple(-float(x) for x in hits[k]), k))[
            : self.policy.candidate_limit
        ]

    def references_for(self, order: CanonicalOrderDraft, text: str) -> tuple[str, ...]:
        """Return only source rows retrieved for this individual clue."""
        result = []
        for key in self._candidates(text, include_context=True):
            assignments = self.groups[key]
            item = self._eligible(order, assignments) or assignments["normal"]
            result.append(item.reference)
        return tuple(result)

    @staticmethod
    def _eligible(order: CanonicalOrderDraft, assignments):
        if len(assignments) == 1:
            return assignments["normal"]
        if order.parcel_service == ParcelService.NORMAL:
            return assignments["normal"]
        if order.parcel_service == ParcelService.BULKY_HEAVY:
            return assignments["bulky"]
        return None

    def search_areas(self) -> list[Area]:
        """Every curated area once, for the tool-loop company search."""
        names = Counter(area for _, area in self.groups)
        # A name repeated in several legacy groups is labelled with its group.
        return [
            Area(
                label=area if names[area] == 1 else f"{area} ({context})",
                group=context,
                route_id=services["normal"].route_id,
                route_name=services["normal"].route_name,
                key=(context, area),
            )
            for (context, area), services in self.groups.items()
        ]

    def area_definition(self, order: CanonicalOrderDraft, key) -> CompanyGeoArea:
        assignments = self.groups[key]
        eligible = self._eligible(order, assignments)
        # Use the stable source area's reference even when no service is
        # eligible. Its empty assignments cannot authorize the normal route.
        item = eligible or assignments["normal"]
        return CompanyGeoArea(
            reference=item.reference,
            name=item.area,
            aliases=name_variants(item.area),
            description=(
                f"Legacy group: {item.area_context}. Applicable test assignment: "
                + (
                    f"{item.route_name}. Sole routes cover both parcel categories. "
                    if eligible and len(assignments) == 1
                    else f"{item.route_name}, from explicit {order.parcel_service}. "
                    if eligible
                    else "none: parcel service is unknown. Is the parcel bulky or heavy? "
                    "Normal/bulky-heavy distinction is missing; retain supported locality "
                    "but leave service/route unresolved for operations review. "
                )
                + "No numeric weight threshold is used. Source labels are not "
                "verified geographic boundaries."
            ),
            assignments=(
                (CompanyGeoAssignment(branch_id=item.branch_id, route_id=item.route_id),)
                if eligible
                else ()
            ),
        )

    def snapshot_for(
        self, order: CanonicalOrderDraft, *, evidence_text: str | None = None
    ) -> CompanyGeoSnapshot:
        text = " ".join(
            value for value in (order.original_address, order.clarified_address) if value
        )
        keys = self._candidates(text)
        if evidence_text:
            keys = list(dict.fromkeys((*keys, *self._candidates(evidence_text))))
        areas = [self.area_definition(order, key) for key in keys]
        return CompanyGeoSnapshot(
            source_references=(f"curated-reference:{self.data.source_sha256}",),
            scope_description=(
                "Owner-curated company reference for local development. "
                "Partial local name-search candidates selected for this address "
                "and explicit parcel service; unknown dual-service areas have no eligible "
                "assignment. Exact weight is optional and never determines category. "
                "Alternatives may be absent. No match does not mean "
                "outside coverage. Test overrides do not establish live policy."
            ),
            coverage_complete=False,
            mapping_version=self.version,
            areas=tuple(areas),
        )
