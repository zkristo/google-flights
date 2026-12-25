"""Reprice Kiwi results with Ryanair's, Wizz Air's and easyJet's own fares (cheaper by a few € to €15),
and add the airlines' cheapest-of-the-day flights Kiwi didn't return."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, timedelta

from .models import Flight
from .providers.easyjet import EASYJET_CODES
from .providers.ryanair import RYANAIR_CODES
from .providers.wizz import WIZZ_CODES


def family(codes: tuple[str, ...]) -> str | None:
    if codes and all(c in RYANAIR_CODES for c in codes):
        return "ryanair"
    if codes and all(c in WIZZ_CODES for c in codes):
        return "wizz"
    if codes and all(c in EASYJET_CODES for c in codes):
        return "easyjet"
    return None


def merge(kiwi: list[Flight], direct: list[Flight]) -> list[Flight]:
    """Combine Kiwi flights with direct airline fares.

    A non-stop Kiwi flight on the same route, at the same minute, by the same airline group is the
    same flight: keep Kiwi's details (exact arrival, flight number) but take the cheaper price and
    the airline's booking link. Direct fares with no Kiwi twin are added as-is.

    A ``day_price`` belongs to just one of that day's flights: the one Kiwi has as the cheapest. If Kiwi
    knows none of them there's no telling which, so it's left out rather than shown on the wrong flight.
    """
    direct = [d for d in direct if d.price > 0]
    by_slot: dict[tuple, int] = {}
    out = list(kiwi)
    for i, f in enumerate(out):
        fam = family(f.carrier_codes)
        if f.stops == 0 and fam:
            by_slot.setdefault((f.origin, f.destination, f.departure, fam), i)
    lowest: dict[tuple, float] = {}  # Kiwi's cheapest per route, day and airline
    for (o, d, dep, fam), i in by_slot.items():
        key = (o, d, dep.date(), fam)
        lowest[key] = min(out[i].price, lowest.get(key, out[i].price))
    known = {slot: out[i].price for slot, i in by_slot.items()}
    for d in direct:
        if d.day_price:
            price = known.get((d.origin, d.destination, d.departure, d.source))
            if price is None or price > lowest[(d.origin, d.destination, d.departure.date(), d.source)]:
                continue
        i = by_slot.get((d.origin, d.destination, d.departure, d.source))
        if i is None:
            out.append(d)
            by_slot[(d.origin, d.destination, d.departure, d.source)] = len(out) - 1
        elif d.price < out[i].price:
            out[i] = replace(out[i], price=d.price, booking_url=d.booking_url, source=d.source)
    return sorted(out, key=lambda f: f.price)


class DirectFares:
    """Looks up Ryanair/Wizz/easyJet fares for airport pairs, only where the airline flies the route."""

    def __init__(self, ryanair=None, wizz=None, easyjet=None):
        self.ryanair = ryanair
        self.wizz = wizz
        self.easyjet = easyjet
        self.failures: dict[str, set[str]] = {}  # airline → routes whose direct fares couldn't be fetched

    def _failed(self, airline: str, o: str, d: str) -> list[Flight]:
        self.failures.setdefault(airline, set()).add(f"{o}→{d}")
        return []

    def summary(self) -> list[str]:
        return [f"{airline} direct prices unavailable for {len(routes)} route(s) ({', '.join(sorted(routes)[:5])}"
                f"{', …' if len(routes) > 5 else ''}); Kiwi prices used there."
                for airline, routes in sorted(self.failures.items())]

    async def _ryanair(self, o: str, d: str, days: set[date], adults: int) -> list[Flight]:
        if not self.ryanair or d not in await self.ryanair.routes(o):
            return []
        try:
            return await self.ryanair.cheapest_per_day(o, d, days, adults)
        except Exception:
            return self._failed("Ryanair", o, d)

    async def _wizz(self, o: str, d: str, days: set[date], adults: int, duration: timedelta | None) -> list[Flight]:
        if not self.wizz or not await self.wizz.flies(o, d):
            return []
        try:
            return await self.wizz.fares(o, d, days, adults, known_duration=duration)
        except Exception:
            return self._failed("Wizz Air", o, d)

    async def _easyjet(self, o: str, d: str, days: set[date], adults: int) -> list[Flight]:
        try:
            return await self.easyjet.fares(o, d, days, adults)
        except Exception:
            return self._failed("easyJet", o, d)

    async def improve(self, flights: list[Flight], pairs: set[tuple[str, str]], days: set[date], adults: int) -> list[Flight]:
        """Return ``flights`` merged with direct fares for every (origin, destination) in ``pairs``."""
        durations: dict[tuple[str, str], timedelta] = {}
        air_minutes: dict[tuple[str, str], int] = {}  # real flight time per route, from Kiwi
        for f in flights:
            if f.stops == 0 and not f.approx_arrival:
                durations.setdefault((f.origin, f.destination), f.arrival - f.departure)
                if f.minutes is not None:
                    air_minutes.setdefault((f.origin, f.destination), f.minutes)
        # easyJet publishes no route list, so only ask about routes where Kiwi found it flying non-stop
        easyjet = {(f.origin, f.destination) for f in flights if f.stops == 0 and family(f.carrier_codes) == "easyjet"}
        tasks = [self._easyjet(o, d, days, adults) for o, d in sorted(easyjet)] if self.easyjet else []
        for o, d in sorted(pairs):
            if len(o) != 3 or len(d) != 3 or o == d:
                continue
            tasks.append(self._ryanair(o, d, days, adults))
            tasks.append(self._wizz(o, d, days, adults, durations.get((o, d))))
        results = await asyncio.gather(*tasks)
        direct = [f if f.minutes is not None or (f.origin, f.destination) not in air_minutes
                  else replace(f, minutes=air_minutes[(f.origin, f.destination)])
                  for batch in results for f in batch]
        return merge(flights, direct)
