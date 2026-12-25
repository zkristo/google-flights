"""Batch mode for the BEST Calendar: price the way to each upcoming event, and home again, day by day.

Reads the calendar's ``data/events.json`` and writes ``data/flights.json``, which the site shows in
each event's details. Run by the calendar's nightly sync routine:

    zagflights events data/events.json --out data/flights.json

For each event, every day you could arrive (two days before it starts … a day after) and every day you
could head home (a day before it ends … two days after) gets its own best options. The two directions
are separate tickets, so any arrival day goes with any day home and the trip costs their sum.

In-person events with destination airports (the ``airports`` field, e.g. ``["ATH"]``) are searched by
bus + flight, and by FlixBus all the way. Events within easy bus reach (the ``bus`` field, e.g.
``"Ljubljana"``) are searched by FlixBus alone. Results are refreshed when older than
``--max-age-hours``, at most ``--limit`` events per run (stalest first).
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from .config import Config
from .models import BusRide, Flight, Leg, PlanResult
from .planner import Query

TZ = ZoneInfo("Europe/Zagreb")
SKIP_TAGS = {"deadline"}
ARRIVE_DAYS = (-2, 1)  # days you might arrive, counted from the event's first day
LEAVE_DAYS = (-1, 2)  # days you might head home, counted from its last day
OPTIONS = 3  # choices kept per day and direction
HOUR = 6.0  # €/hour, to tell which of several in-between options is the best trade
HOUR_SAVED = 1.0  # a slower option must save at least this many € for each extra hour
WORTH_IT = 90  # a dearer option is only kept when it saves at least this many minutes
NIGHT_COST = 5.0  # ranking only: setting off or arriving 00:00–06:00 must be this much cheaper to win
MAX_RIDE = timedelta(hours=24)  # longest bus ride offered all the way to an event with an airport
PATCHY = 0.15  # share of failed searches above which a run doesn't replace good prices…
KEEP_HOURS = 72  # …younger than this
FORMAT = 4  # bump when the entry shape changes, so older entries are searched again
BusSearch = Callable[[str, str, date], Awaitable[list[BusRide]]]  # (from city, to city, day) → rides


def now_local() -> datetime:
    return datetime.now(TZ).replace(second=0, microsecond=0)


def iso_local(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def plain_date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Target:
    """An event we can search flights for."""

    id: str
    title: str
    airports: tuple[str, ...]
    out: date  # arrive by this day (the event's first day)
    back: date  # fly home on this day (the event's last day)
    bus: str | None = None  # FlixBus city for events within bus reach (searched by bus only)
    places: tuple[str, ...] = ()  # towns named in the event's location, to try as FlixBus stops

    @property
    def destination(self) -> str:
        return f"bus:{self.bus}" if self.bus else ",".join(self.airports)

    @property
    def arrive_days(self) -> list[date]:
        return [self.out + timedelta(days=k) for k in range(ARRIVE_DAYS[0], ARRIVE_DAYS[1] + 1)]

    @property
    def leave_days(self) -> list[date]:
        return [self.back + timedelta(days=k) for k in range(LEAVE_DAYS[0], LEAVE_DAYS[1] + 1)]

    @property
    def key(self) -> dict:
        """What the cached result depends on; a change forces a new search."""
        return {"destination": self.destination, "out": self.out.isoformat(), "back": self.back.isoformat(),
                "format": FORMAT}


def towns(location: dict) -> tuple[str, ...]:
    """The towns in a location's city line: "Schnaittach (near Erlangen), Germany" → Schnaittach, Erlangen."""
    parts = [re.sub(r"^near\s+", "", p.strip(), flags=re.I) for p in re.split(r"[(),/]", location.get("city") or "")]
    parts = [p for p in parts if p]
    return tuple(dict.fromkeys(parts[:-1] if len(parts) > 1 else parts))[:3]  # the last part is the country


def targets(events: list[dict], today: date, horizon_days: int) -> tuple[list[Target], list[tuple[str, str]]]:
    """Events worth a flight search, plus (id, reason) for in-person events we had to skip."""
    found, skipped = [], []
    for e in events:
        if e.get("tag") in SKIP_TAGS or e.get("status") == "cancelled":
            continue
        loc = e.get("location") or {}
        if not loc.get("name") or loc["name"].strip().lower() == "online":
            continue
        start = plain_date(e.get("start"))
        end = plain_date(e.get("end")) or start
        if not start or start <= today or start > today + timedelta(days=horizon_days):
            continue
        airports = tuple(a.strip().upper() for a in e.get("airports") or [] if isinstance(a, str) and len(a.strip()) == 3)
        bus = e.get("bus").strip() if isinstance(e.get("bus"), str) else ""
        if not airports and not bus:
            skipped.append((e.get("id", "?"), "no airports or bus field"))
            continue
        found.append(Target(e["id"], e.get("title", ""), airports, start, max(end, start),
                            bus=None if airports else bus, places=towns(loc)))
    return found, skipped


# ------------------------------------------------------------------ JSON for the website

def _t(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M")


def _flight(f: Flight, cities: dict[str, str], hop: bool = False) -> dict:
    return {
        "kind": "flight", "hop": hop, "from": f.origin, "to": f.destination,
        "fromName": f.origin_name, "toName": f.destination_name,
        "fromCity": cities.get(f.origin), "toCity": cities.get(f.destination),
        "dep": _t(f.departure), "arr": _t(f.arrival), "approxArrival": f.approx_arrival, "minutes": f.minutes,
        "price": f.price, "carriers": list(f.carriers), "via": list(f.route[1:-1]) if f.stops else [],
        "parts": [{"from": p.origin, "to": p.destination, "fromName": p.origin_name, "toName": p.destination_name,
                   "fromCity": p.origin_city, "toCity": p.destination_city, "dep": _t(p.departure), "arr": _t(p.arrival), "minutes": p.minutes, "carrier": p.carrier}
                  for p in f.segments],
        "source": f.source, "url": f.booking_url,
    }


def _bus(b: BusRide, transfer: dict | None = None) -> dict:
    return {"kind": "bus", "from": b.from_station, "to": b.to_station, "dep": _t(b.departure), "arr": _t(b.arrival),
            "minutes": b.minutes, "price": b.price, "changes": b.transfers, "url": b.booking_url, "transfer": transfer}


def leg_json(leg: Leg, cities: dict[str, str]) -> dict:
    steps: list[dict] = []
    if leg.bus is None:
        where = "Home → Zagreb airport" if leg.direction == "out" else "Zagreb airport → home"
        steps.append({"kind": "transfer", "text": where, "minutes": leg.ground_minutes, "price": leg.ground_cost})
    else:
        stop = leg.stop
        steps.append(_bus(leg.bus, {"minutes": stop.transfer_min, "price": stop.transfer_cost}
                          if stop and (stop.transfer_min or stop.transfer_cost) else None))
    flights = [_flight(leg.flight, cities)]
    if leg.hop:
        flights = [_flight(leg.hop, cities, hop=True), *flights] if leg.direction == "out" else [*flights, _flight(leg.hop, cities, hop=True)]
    return {"mode": "fly", "airport": leg.hub.code, "airportName": leg.hub.name, "total": leg.total,
            "minutes": leg.minutes, "steps": [*steps, *flights] if leg.direction == "out" else [*flights, *steps]}


# ------------------------------------------------------------------ options per day

@dataclass(frozen=True)
class Option:
    """One way to make one direction of the trip."""

    day: date  # the day you arrive at the event, or the day you head home
    starts: datetime
    ends: datetime
    minutes: int
    leg: dict

    @property
    def total(self) -> float:
        return self.leg["total"]

    @property
    def rank(self) -> tuple:
        night = sum(t.hour < 6 for t in (self.starts, self.ends))
        return (round(self.total + NIGHT_COST * night, 2), self.minutes, self.starts)


def leg_option(leg: Leg, cities: dict[str, str] | None = None) -> Option:
    day = leg.flight.arrival.date() if leg.direction == "out" else leg.flight.departure.date()
    return Option(day, leg.starts, leg.ends, leg.minutes, leg_json(leg, cities or {}))


def ride_option(direction: str, r: BusRide) -> Option:
    minutes = r.minutes if r.minutes is not None else round((r.arrival - r.departure).total_seconds() / 60)
    leg = {"mode": "bus", "airport": None, "airportName": None, "total": round(r.price, 2), "minutes": minutes,
           "steps": [_bus(r)]}
    return Option((r.arrival if direction == "out" else r.departure).date(), r.departure, r.arrival, minutes, leg)


def choose(options: list[Option]) -> list[Option]:
    """The cheapest option, then dearer ones only when each gets you there clearly faster.

    The cheapest gives way when it saves next to nothing: nobody rides 8 hours longer for €2. When that leaves too many: the cheapest, the fastest, and the best trade of price for time between them.
    """
    kept: list[Option] = []
    for o in sorted(options, key=lambda o: o.rank):
        if not kept or o.minutes <= kept[-1].minutes - WORTH_IT:
            kept.append(o)
    sensible: list[Option] = []
    for o in reversed(kept):  # from the fastest: is going slower worth it?
        if not sensible or sensible[0].rank[0] - o.rank[0] >= HOUR_SAVED * (o.minutes - sensible[0].minutes) / 60:
            sensible.insert(0, o)
    kept = sensible
    if len(kept) > OPTIONS:
        between = sorted(kept[1:-1], key=lambda o: o.total + HOUR * o.minutes / 60)[: OPTIONS - 2]
        kept = [o for o in kept if o in (kept[0], kept[-1]) or o in between]
    return kept


def by_day(days: list[date], options: list[Option]) -> list[dict]:
    return [{"day": d.isoformat(), "options": [o.leg for o in choose([o for o in options if o.day == d])]} for d in days]


def airport_cities(res: PlanResult | None) -> dict[str, str]:
    """IATA code → city. Kiwi names the cities; the airlines' own fares only have codes."""
    cities: dict[str, str] = {}
    for leg in (*res.out_legs, *res.back_legs) if res else ():
        for f in filter(None, (leg.flight, leg.hop)):
            for code, city in ((f.origin, f.origin_city), (f.destination, f.destination_city)):
                if city:
                    cities.setdefault(code, city)
    return cities


def summarise(target: Target, res: PlanResult | None, outs: list[BusRide], backs: list[BusRide],
              searched_at: datetime) -> dict:
    """The event's entry in flights.json: the best ways there and home for each day around the event."""
    cities = airport_cities(res)
    there = [leg_option(leg, cities) for leg in res.out_legs] if res else []
    home = [leg_option(leg, cities) for leg in res.back_legs] if res else []
    there += [ride_option("out", r) for r in outs]
    home += [ride_option("back", r) for r in backs]
    entry = {
        "title": target.title,
        **target.key,
        "searchedAt": iso_local(searched_at),
        "there": by_day(target.arrive_days, there),
        "home": by_day(target.leave_days, home),
    }
    if res and res.failed_searches:
        entry["missed"] = f"{res.failed_searches} of {res.searches} flight searches got no answer"
    return entry


def has_prices(entry: dict | None) -> bool:
    """Is there at least one way there and one way home?"""
    return bool(entry) and all(any(d["options"] for d in entry.get(k) or []) for k in ("there", "home"))


def cheapest(entry: dict) -> float | None:
    """The cheapest trip on any of the days (for the run's log)."""
    if not has_prices(entry):
        return None
    return round(sum(min(o["total"] for d in entry[k] for o in d["options"]) for k in ("there", "home")), 2)


# ------------------------------------------------------------------ buses all the way

async def bus_rides(target: Target, home: str, cities: list[str], bus_search: BusSearch,
                    today: date) -> tuple[list[BusRide], list[BusRide]]:
    """Rides home → ``cities`` that arrive on one of the arrival days, and rides back on the days home."""
    first = target.arrive_days[0] - timedelta(days=1)  # a long ride sets off the day before
    out_days = [first + timedelta(days=k) for k in range((target.arrive_days[-1] - first).days + 1)]
    outs, backs = await asyncio.gather(
        asyncio.gather(*(bus_search(home, c, d) for c in cities for d in out_days if d > today)),
        asyncio.gather(*(bus_search(c, home, d) for c in cities for d in target.leave_days if d > today)))

    def usable(r: BusRide) -> bool:
        return r.arrival - r.departure <= MAX_RIDE

    return [r for rs in outs for r in rs if usable(r)], [r for rs in backs for r in rs if usable(r)]


def bus_cities(target: Target, res: PlanResult | None) -> list[str]:
    """Where a bus could drop you: the event's own town, else the city its airport belongs to."""
    if target.bus:
        return [target.bus]
    near = [leg.flight.destination_city for leg in res.out_legs] if res else []
    return list(dict.fromkeys(c for c in (*target.places, *near) if c))[:4]


# ------------------------------------------------------------------ batch run

def _age_hours(entry: dict | None, now: datetime) -> float:
    try:
        return (now - datetime.fromisoformat(entry["searchedAt"])).total_seconds() / 3600
    except (TypeError, KeyError, ValueError):
        return float("inf")


async def _all_the_way(t: Target, res: PlanResult | None, home: str, bus_search: BusSearch | None, has_city,
                       today: date, progress) -> tuple[list[BusRide], list[BusRide]]:
    if bus_search is None:
        return [], []
    try:
        cities = bus_cities(t, res)
        if not t.bus:  # a town FlixBus doesn't serve would match some other place
            known = await asyncio.gather(*(has_city(c) for c in cities)) if has_city else [False] * len(cities)
            cities = [c for c, ok in zip(cities, known) if ok]
        return await bus_rides(t, home, cities, bus_search, today)
    except Exception as exc:
        if t.bus:
            raise
        progress(f"   no direct buses: {exc}")  # flights still count
        return [], []


async def refresh(
    events_path: Path,
    out_path: Path,
    config: Config,
    search: Callable,  # async (Query, Config) -> PlanResult
    bus_search: BusSearch | None = None,
    has_city: Callable[[str], Awaitable[bool]] | None = None,  # does FlixBus stop in a city by this name?
    max_age_hours: float = 20,
    limit: int = 4,
    horizon_days: int = 180,
    today: date | None = None,
    progress: Callable[[str], None] = print,
) -> dict:
    now = now_local()
    today = today or now.date()
    events = json.loads(events_path.read_text(encoding="utf-8")).get("events", [])
    old = {}
    if out_path.exists():
        try:
            old = json.loads(out_path.read_text(encoding="utf-8")).get("events", {})
        except ValueError:
            old = {}

    found, skipped = targets(events, today, horizon_days)
    entries: dict[str, dict] = {}
    due: list[tuple[float, Target]] = []
    for t in found:
        prev = old.get(t.id)
        same = prev is not None and all(prev.get(k) == v for k, v in t.key.items())
        if same:
            entries[t.id] = prev
        age = _age_hours(prev, now) if same else float("inf")
        if age >= max_age_hours:
            due.append((age, t))
    due.sort(key=lambda at: -at[0])  # stalest (or never searched) first

    searched, failed = [], []
    for _age, t in due[:limit]:
        progress(f"{'🚌' if t.bus else '✈'} {t.title}: {t.destination} {t.out} → {t.back}")
        try:
            res = None
            if t.bus:
                if bus_search is None:
                    raise RuntimeError("no bus search available")
            else:
                soonest = (today - t.out).days + 1  # from tomorrow on
                res = await search(Query(t.destination, t.out, t.back, back_span=LEAVE_DAYS,
                                         out_span=(max(ARRIVE_DAYS[0], soonest), ARRIVE_DAYS[1])), config)
            outs, backs = await _all_the_way(t, res, config.settings.home, bus_search, has_city, today, progress)
            entry, prev = summarise(t, res, outs, backs, now_local()), entries.get(t.id)
            patchy = res is not None and res.failed_searches > PATCHY * max(res.searches, 1)
            if (patchy or not has_prices(entry)) and has_prices(prev) and _age_hours(prev, now) < KEEP_HOURS:
                raise RuntimeError(entry.get("missed") or "nothing found this time")
            entries[t.id] = entry
            total = cheapest(entry)
            progress(f"   {f'from €{total:.2f}' if total else 'nothing found'}{' · ' + entry['missed'] if 'missed' in entry else ''}")
            searched.append(t.id)
        except Exception as exc:  # keep the last good result; note the error
            prev = entries.get(t.id) or {"title": t.title, **t.key, "there": [], "home": []}
            progress(f"   kept the previous prices: {exc}")
            entries[t.id] = {**prev, "lastError": f"{type(exc).__name__}: {exc}"[:300]}
            failed.append(t.id)

    events_out = dict(sorted(entries.items()))
    changed = events_out != old or not out_path.exists()
    if changed:  # leave the file alone otherwise, so the routine has nothing to commit
        data = {"updatedAt": iso_local(now_local()), "origin": config.settings.home, "events": events_out}
        out_path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"searched": searched, "failed": failed, "skipped": skipped, "written": changed,
            "pending": [t.id for _a, t in due[limit:]], "kept": len(entries) - len(searched)}
