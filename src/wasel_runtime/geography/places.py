"""Lebanon-restricted Google Places text search for the tool-loop resolver.

Returns each place's name, address and the neighbourhood/town/district names Google
assigns. A place is evidence of where a landmark is, not of the customer's door.
"""

from decimal import Decimal

from wasel_core.geography.execution import DependencyFailure, active_evaluation
from wasel_runtime.geography.http import JsonHTTP

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
LEBANON = {
    "rectangle": {
        "low": {"latitude": 33.05, "longitude": 35.10},
        "high": {"latitude": 34.70, "longitude": 36.65},
    }
}
AREA_TYPES = (
    "neighborhood",
    "sublocality_level_1",
    "sublocality",
    "locality",
    "administrative_area_level_2",
    "administrative_area_level_1",
)
RESULTS = 5


class GooglePlaceSearch:
    def __init__(self, http: JsonHTTP, api_key: str, *, request_upper_usd: Decimal) -> None:
        self.http = http
        self.api_key = api_key
        self.request_upper_usd = request_upper_usd

    async def __call__(self, query: str) -> list[dict]:
        context = active_evaluation.get()
        if context is None:
            raise ValueError("Google place search requires an active evaluation")
        if not query.strip():
            return []
        reply = await self.http.request(
            "POST",
            SEARCH_URL,
            context=context,
            timeout=context.remaining(context.limits.evidence_seconds),
            upper_usd=self.request_upper_usd,
            headers={
                "X-Goog-Api-Key": self.api_key,
                "X-Goog-FieldMask": "places.id,places.displayName,places.formattedAddress,"
                "places.addressComponents,places.googleMapsUri",
            },
            body={
                "textQuery": query[:200],
                "maxResultCount": RESULTS,
                "languageCode": "en",
                "regionCode": "LB",
                "locationRestriction": LEBANON,
            },
        )
        raw = reply.get("places", [])
        if not isinstance(raw, list):
            raise DependencyFailure("invalid_provider_shape")
        places = []
        for place in raw[:RESULTS]:
            if not isinstance(place, dict) or not isinstance(place.get("id"), str):
                raise DependencyFailure("invalid_provider_shape")
            areas = []
            for component in place.get("addressComponents") or []:
                types = component.get("types") if isinstance(component, dict) else None
                kind = next((t for t in AREA_TYPES if t in (types or [])), None)
                if kind and isinstance(component.get("longText"), str):
                    areas.append(f"{kind}: {component['longText']}")
            name = (place.get("displayName") or {}).get("text")
            reference = "google:place:" + place["id"]
            context.source_attributions[reference] = {
                "reference": reference,
                "provider": "Google Maps",
                "url": place.get("googleMapsUri"),
                "attribution": {"title": name, "url": place.get("googleMapsUri")},
            }
            places.append(
                {
                    "reference": reference,
                    "name": name,
                    "address": place.get("formattedAddress"),
                    "areas": areas,
                }
            )
        return places
