"""easyJet's own fares: the lowest fare per day on a route, from the API behind easyjet.com's fare calendar.

Kiwi adds a mark-up on easyJet (VCE→LYS: €60 on Kiwi, €44.49 at easyJet), so this matters more than
for any other airline. One request answers a whole route for a year.
"""

from __future__ import annotations

from datetime import date, datetime

from ..models import Flight
from .base import HttpClient

FARES_URL = "https://www.easyjet.com/api/routepricing/v3/searchfares/GetLowestDailyFares"
FARE_TTL = 60 * 60

EASYJET_CODES = ("U2", "EC", "DS")  # easyJet UK, Europe, Switzerland


def booking_url(o: str, d: str, day: date, adults: int) -> str:
    return (f"https://www.easyjet.com/deeplink?lang=EN&dep={o}&dest={d}&dd={day:%Y-%m-%d}"
            f"&apax={adults}&cpax=0&ipax=0&isOneWay=on&SearchFrom=SearchPod")


def parse_daily_fares(data: list[dict], o: str, d: str, days: set[date], adults: int) -> list[Flight]:
    flights = []
    for fare in data or []:
        price = fare.get("outboundPrice")
        if not price or fare.get("serviceError") or not fare.get("departureDateTime") or not fare.get("arrivalDateTime"):
            continue
        if fare.get("departureAirport") != o or fare.get("arrivalAirport") != d:
            continue
        dep, arr = datetime.fromisoformat(fare["departureDateTime"]), datetime.fromisoformat(fare["arrivalDateTime"])
        if dep.date() not in days:
            continue
        number = str(fare.get("flightNumber") or "")
        flights.append(Flight(
            id=f"U2-{o}-{d}-{dep:%Y%m%d%H%M}", origin=o, destination=d, origin_name=o, destination_name=d,
            departure=dep, arrival=arr, price=round(float(price) * adults, 2), carriers=("easyJet",),
            flight_numbers=(f"U2{number}",) if number else (), stops=0, booking_url=booking_url(o, d, dep.date(), adults),
            route=(o, d), carrier_codes=("U2",), source="easyjet",
        ))
    return flights


class EasyJetClient(HttpClient):
    name = "easyJet"

    def __init__(self, **kw):
        super().__init__(concurrency=2, **kw)

    async def fares(self, o: str, d: str, days: set[date], adults: int = 1) -> list[Flight]:
        """Cheapest easyJet flight o → d on each of ``days``."""
        async def fetch():
            resp = await self.request("GET", FARES_URL, params={"departureAirport": o, "arrivalAirport": d, "currency": "EUR"})
            return resp.json()

        return parse_daily_fares(await self.cached("easyjet-fares", (o, d), FARE_TTL, fetch), o, d, days, adults)
