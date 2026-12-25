from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import date, datetime, timedelta

from conftest import bus, dt, flight
from zagflights.models import BusRide

from zagflights import cli
from zagflights import events as ev
from zagflights.config import Hub
from zagflights.models import Leg
from zagflights.planner import Query, combine
from zagflights.providers.flixbus import FlixBusClient

TODAY = date(2026, 10, 12)
NOW = datetime(2026, 10, 12, 19, 0, tzinfo=ev.TZ)


def event(id, start, end=None, airports=("ATH",), tag="meeting", location="Hotel Athens", **extra):
    e = {"id": id, "title": f"Event {id}", "tag": tag, "start": start, "end": end,
         "location": {"name": location} if location else None, **extra}
    if airports is not None:
        e["airports"] = list(airports)
    return e


def test_targets_picks_upcoming_in_person_events_with_airports():
    found, skipped = ev.targets([
        event("dl", "2026-11-01", tag="deadline"),
        event("cancelled", "2026-11-06", status="cancelled"),
        event("online", "2026-11-06", location="Online"),
        event("nowhere", "2026-11-06", location=None),
        event("today", "2026-10-12"),
        event("far", "2027-06-01"),
        event("no-airports", "2026-11-06", airports=None),
        event("ok", "2026-11-06T18:00+01:00", "2026-11-09", airports=("ath", "gpa", "nonsense")),
        event("one-day", "2026-11-20"),
        event("by-bus", "2026-11-04", "2026-11-08", airports=None, bus=" Ljubljana "),
        event("both", "2026-11-04", airports=("LJU",), bus="Ljubljana"),
    ], TODAY, horizon_days=180)
    assert [t.id for t in found] == ["ok", "one-day", "by-bus", "both"]
    assert found[2].bus == "Ljubljana" and found[2].destination == "bus:Ljubljana" and found[2].airports == ()
    assert found[3].bus is None and found[3].destination == "LJU"  # airports win: buses to hubs are searched anyway
    found = found[:2]
    ok, one = found
    assert ok.airports == ("ATH", "GPA") and ok.destination == "ATH,GPA"
    assert (ok.out, ok.back) == (date(2026, 11, 6), date(2026, 11, 9))
    assert one.back == one.out == date(2026, 11, 20)
    assert ok.key == {"destination": "ATH,GPA", "out": "2026-11-06", "back": "2026-11-09", "format": ev.FORMAT}
    assert skipped == [("no-airports", "no airports or bus field")]


def _legs(config) -> dict[str, Leg]:
    """Out on 6 Nov, back on 9 Nov, with cheaper options that miss the event's days."""
    zag, bud, vce = config.hubs["ZAG"], config.hubs["BUD"], config.hubs["VCE"]
    bgy = Hub("BGY", "Bergamo", via_flight=True)
    out_bus = Leg("out", bud, flight("BUD", "ATH", "2026-11-06T09:00", "2026-11-06T12:00", 20),
                  bus("Zagreb", "Budapest Airport", "2026-11-05T23:00", "2026-11-06T05:00", 15),
                  bud.stops[0], 15, 5, timedelta(hours=4), True)
    out_hop = Leg("out", bgy, flight("BGY", "ATH", "2026-11-06T11:00", "2026-11-06T14:00", 25), None, None,
                  8, 45, timedelta(hours=3, minutes=30), False,
                  hop=flight("ZAG", "BGY", "2026-11-06T06:00", "2026-11-06T07:30", 15))
    out_late = Leg("out", zag, flight("ZAG", "ATH", "2026-11-06T22:00", "2026-11-07T00:30", 10), None, None,
                   8, 45, timedelta(0), False)  # lands the day after the event starts
    out_early = Leg("out", zag, flight("ZAG", "ATH", "2026-11-05T10:00", "2026-11-05T12:00", 5), None, None,
                    8, 45, timedelta(0), False)  # a day early
    back_bus = Leg("back", vce, replace(flight("ATH", "VCE", "2026-11-09T20:00", "2026-11-09T21:30", 30), minutes=150),
                   bus("Venice Airport", "Zagreb", "2026-11-10T03:00", "2026-11-10T07:00", 20),
                   vce.stops[0], 20, 5, timedelta(hours=5, minutes=30), True)
    back_early = Leg("back", zag, flight("ATH", "ZAG", "2026-11-08T10:00", "2026-11-08T12:00", 10), None, None,
                     8, 45, timedelta(0), False)
    back_late = Leg("back", zag, flight("ATH", "ZAG", "2026-11-10T10:00", "2026-11-10T12:00", 80), None, None,
                    8, 45, timedelta(0), False)
    return dict(out_bus=out_bus, out_hop=out_hop, out_late=out_late, out_early=out_early,
                back_bus=back_bus, back_early=back_early, back_late=back_late)


def ride(frm, to, dep, arr, price, changes=0):
    return BusRide(uid=f"{frm}{dep}", from_city=frm, to_city=to, from_station=frm, to_station=to,
                   departure=dt(dep), arrival=dt(arr), price=price, transfers=changes, booking_url="https://flix.test")


def _plan(config, names=("out_bus", "out_hop", "out_late", "out_early", "back_bus", "back_early")):
    legs = _legs(config)
    q = Query("ATH", date(2026, 11, 6), date(2026, 11, 9), flex=1, top=20)
    return combine(q, [legs[n] for n in names if n.startswith("out")], [legs[n] for n in names if n.startswith("back")])


TOMATO = ev.Target("ok", "aRM Tomato", ("ATH",), date(2026, 11, 6), date(2026, 11, 9))


def days(entry, way):
    """{"11-06": [totals…]} for the days that have options."""
    return {d["day"][5:]: [o["total"] for o in d["options"]] for d in entry[way] if d["options"]}


def test_summarise_prices_every_day_on_its_own(config):
    entry = ev.summarise(TOMATO, _plan(config), [], [], NOW)
    assert entry["destination"] == "ATH" and entry["out"] == "2026-11-06" and entry["back"] == "2026-11-09"
    assert entry["searchedAt"] == "2026-10-12T19:00+02:00" and "missed" not in entry
    # two days early … one day late, and one day early … two days late: always listed, even when empty
    assert [d["day"][5:] for d in entry["there"]] == ["11-04", "11-05", "11-06", "11-07"]
    assert [d["day"][5:] for d in entry["home"]] == ["11-08", "11-09", "11-10", "11-11"]
    # the day is the day you land: the flight at 22:00 on the 6th lands on the 7th
    assert days(entry, "there") == {"11-05": [13], "11-06": [35, 48], "11-07": [18]}
    assert days(entry, "home") == {"11-08": [18], "11-09": [50]}
    assert ev.has_prices(entry) and ev.cheapest(entry) == 31

    bus = entry["there"][2]["options"][0]
    assert [s["kind"] for s in bus["steps"]] == ["bus", "flight"] and bus["airport"] == "BUD" and bus["mode"] == "fly"
    assert bus["minutes"] == 13 * 60  # 23:00 → 12:00, waits included
    assert bus["steps"][0]["dep"] == "2026-11-05T23:00" and bus["steps"][0]["transfer"] == {"minutes": 5, "price": 0}
    assert bus["steps"][1]["url"].startswith("https://") and bus["steps"][1]["minutes"] is None
    hop = entry["there"][2]["options"][1]  # €13 more but five hours less on the way
    assert [(s["kind"], s.get("hop")) for s in hop["steps"]] == [("transfer", None), ("flight", True), ("flight", False)]
    assert hop["steps"][0] == {"kind": "transfer", "text": "Home → Zagreb airport", "minutes": 45, "price": 8}
    assert entry["home"][1]["options"][0]["steps"][0]["minutes"] == 150  # real air time, not the clocks
    json.dumps(entry)  # plain JSON all the way down


def test_cities_come_from_whichever_flight_names_them(config):
    res = _plan(config)
    named = replace(res.back_legs[0].flight, origin_city="Athens")
    res.back_legs[0] = replace(res.back_legs[0], flight=named)
    entry = ev.summarise(TOMATO, res, [], [], NOW)
    flight = entry["there"][2]["options"][0]["steps"][1]
    assert flight["to"] == "ATH" and flight["toCity"] == "Athens" and flight["fromCity"] is None


def test_a_bus_all_the_way_competes_with_flying(config):
    ride_there = replace(ride("Zagreb", "Athens", "2026-11-05T08:00", "2026-11-06T06:00", 20))
    entry = ev.summarise(TOMATO, _plan(config), [ride_there], [], NOW)
    first, *rest = entry["there"][2]["options"]
    assert first["mode"] == "bus" and first["total"] == 20 and first["minutes"] == 22 * 60 and len(first["steps"]) == 1
    assert [o["total"] for o in rest] == [35, 48]  # faster, so still worth showing


def _opt(total, hours, start="2026-11-06T09:00"):
    leg = {"total": total}
    return ev.Option(date(2026, 11, 6), dt(start), dt(start) + timedelta(hours=hours), int(hours * 60), leg)


def test_choose_keeps_only_meaningfully_faster_options():
    kept = lambda *o: [x.total for x in ev.choose(list(o))]
    assert kept(_opt(50, 10), _opt(30, 12)) == [30, 50]
    assert kept(_opt(50, 11), _opt(30, 12)) == [30]  # an hour isn't worth another line
    assert kept(_opt(50, 14), _opt(30, 12)) == [30]  # dearer and slower
    assert kept(_opt(105.38, 10.2), _opt(107, 2.2)) == [107]  # eight hours longer to save €1.62: no
    assert kept(_opt(60, 23), _opt(64, 14), _opt(158, 10)) == [64, 158]
    # too many: the cheapest, the fastest, and the best trade between (€82 for 9.8 h, not €74 for 14 h)
    assert kept(_opt(64, 22), _opt(74, 14), _opt(82, 9.8), _opt(119, 6.7)) == [64, 82, 119]
    # setting off at 02:00 has to save more than a few euros
    assert kept(_opt(27, 6, "2026-11-06T02:00"), _opt(30, 6)) == [30]
    assert kept(_opt(20, 6, "2026-11-06T02:00"), _opt(30, 6)) == [20]


def test_towns_reads_the_places_in_a_city_line():
    assert ev.towns({"city": "Schnaittach (near Erlangen), Germany"}) == ("Schnaittach", "Erlangen")
    assert ev.towns({"city": "Lyon, France"}) == ("Lyon",) and ev.towns({"city": "Bratislava"}) == ("Bratislava",)
    assert ev.towns({}) == ()


class FakeSearch:
    def __init__(self, result, fail=()):
        self.result, self.fail, self.calls, self.queries = result, set(fail), [], []

    async def __call__(self, q, cfg):
        self.calls.append((q.destination, q.out_date, q.back_date))
        self.queries.append(q)
        if q.destination in self.fail:
            raise RuntimeError("Kiwi is down")
        return self.result


def _write_events(path, items):
    path.write_text(json.dumps({"updatedAt": None, "events": items}), encoding="utf-8")


def _read(tmp_path):
    return json.loads((tmp_path / "flights.json").read_text(encoding="utf-8"))["events"]


def _run(tmp_path, config, search, **kw):
    kw.setdefault("today", TODAY)
    return asyncio.run(ev.refresh(tmp_path / "events.json", tmp_path / "flights.json", config, search,
                                  progress=lambda m: None, **kw))


def test_refresh_searches_keeps_fresh_and_redoes_stale(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _write_events(tmp_path / "events.json", [
        event("a", "2026-11-06", "2026-11-09"),
        event("b", "2026-11-06", "2026-11-09", airports=("ATH", "GPA")),
        event("c", "2026-11-06", "2026-11-09", airports=("SKG",)),
        event("bus-only", "2026-11-06", airports=None),
    ])
    search = FakeSearch(_plan(config))
    report = _run(tmp_path, config, search, limit=2)
    assert len(search.calls) == 2
    assert report["pending"] and report["written"] and report["skipped"] == [("bus-only", "no airports or bus field")]
    data = json.loads((tmp_path / "flights.json").read_text(encoding="utf-8"))
    assert data["origin"] == "Zagreb" and data["updatedAt"] == "2026-10-12T19:00+02:00"
    assert len(data["events"]) == 2 and ev.cheapest(data["events"][report["searched"][0]]) == 31

    # next run: only the one never searched is due
    search.calls.clear()
    report = _run(tmp_path, config, search, limit=2)
    assert len(search.calls) == 1 and report["kept"] == 2 and not report["pending"]

    # nothing due → the file is left untouched (no commit for the routine)
    before = (tmp_path / "flights.json").read_text(encoding="utf-8")
    search.calls.clear()
    report = _run(tmp_path, config, search)
    assert search.calls == [] and report["written"] is False
    assert (tmp_path / "flights.json").read_text(encoding="utf-8") == before

    # a changed date re-searches that event at once; an old result is re-searched too
    _write_events(tmp_path / "events.json", [
        event("a", "2026-11-07", "2026-11-09"),
        event("b", "2026-11-06", "2026-11-09", airports=("ATH", "GPA")),
        event("c", "2026-11-06", "2026-11-09", airports=("SKG",)),
    ])
    monkeypatch.setattr(ev, "now_local", lambda: NOW + timedelta(hours=21))
    search.calls.clear()
    report = _run(tmp_path, config, search, limit=1)
    assert search.calls[0][1] == date(2026, 11, 7) and report["searched"] == ["a"] and len(report["pending"]) == 2


def test_refresh_keeps_old_prices_on_error_and_drops_past_events(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _write_events(tmp_path / "events.json", [event("a", "2026-11-06", "2026-11-09"),
                                             event("gone", "2026-10-20", "2026-10-22")])
    _run(tmp_path, config, FakeSearch(_plan(config)))
    monkeypatch.setattr(ev, "now_local", lambda: NOW + timedelta(days=10))
    report = _run(tmp_path, config, FakeSearch(_plan(config), fail={"ATH"}), today=date(2026, 10, 22))
    assert report["failed"] == ["a"]
    data = json.loads((tmp_path / "flights.json").read_text(encoding="utf-8"))
    assert list(data["events"]) == ["a"]
    assert ev.cheapest(data["events"]["a"]) == 31 and "Kiwi is down" in data["events"]["a"]["lastError"]


def test_cli_events_command(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _write_events(tmp_path / "events.json", [event("a", "2026-11-06", "2026-11-09")])
    res = _plan(config)

    async def fake_find(q, cfg, **kw):
        return res

    async def no_rides(self, *a, **kw):
        return []

    async def anywhere(self, name):
        return True

    monkeypatch.setattr(cli, "find_trips", fake_find)
    monkeypatch.setattr(FlixBusClient, "search", no_rides)
    monkeypatch.setattr(FlixBusClient, "has_city", anywhere)
    out = tmp_path / "flights.json"
    assert cli.main(["events", str(tmp_path / "events.json"), "--out", str(out)]) == 0
    assert ev.cheapest(json.loads(out.read_text(encoding="utf-8"))["events"]["a"]) == 31


# ------------------------------------------------------------------ buses

OUTS = [
    ride("Zagreb", "Ljubljana", "2026-11-03T22:00", "2026-11-04T00:20", 9.99),  # leaves the evening before
    ride("Zagreb", "Ljubljana", "2026-11-04T02:00", "2026-11-04T04:20", 12.99),  # night ride on the day
    ride("Zagreb", "Ljubljana", "2026-11-04T08:00", "2026-11-04T10:20", 12.99),
    ride("Zagreb", "Ljubljana", "2026-11-04T15:00", "2026-11-04T17:20", 14.99),
    ride("Zagreb", "Ljubljana", "2026-11-03T08:00", "2026-11-03T10:20", 7.99),  # a day early
]
BACKS = [
    ride("Ljubljana", "Zagreb", "2026-11-08T12:00", "2026-11-08T14:20", 11.99),
    ride("Ljubljana", "Zagreb", "2026-11-08T18:00", "2026-11-08T20:20", 13.99),
    ride("Ljubljana", "Zagreb", "2026-11-09T10:00", "2026-11-09T12:20", 6.99),  # a day late
]


def rides_between(calls=None):
    async def bus_search(frm, to, day):
        if calls is not None:
            calls.append((frm, to, day))
        return [r for r in OUTS + BACKS if r.from_city == frm and r.departure.date() == day]
    return bus_search


async def no_flights(q, cfg):
    raise AssertionError("bus events must not search flights")


def test_bus_events_search_buses_only(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _write_events(tmp_path / "events.json", [event("cel", "2026-11-04", "2026-11-08", airports=None, bus="Ljubljana")])
    calls = []
    report = _run(tmp_path, config, no_flights, bus_search=rides_between(calls))
    assert report["searched"] == ["cel"] and {c[:2] for c in calls} == {("Zagreb", "Ljubljana"), ("Ljubljana", "Zagreb")}
    out_days, back_days = ([c[2] for c in calls if c[0] == frm] for frm in ("Zagreb", "Ljubljana"))
    assert (min(out_days), max(out_days)) == (date(2026, 11, 1), date(2026, 11, 5))  # from the evening before
    assert (min(back_days), max(back_days)) == (date(2026, 11, 7), date(2026, 11, 10))
    entry = _read(tmp_path)["cel"]
    assert days(entry, "there") == {"11-03": [7.99], "11-04": [12.99]} and days(entry, "home") == {"11-08": [11.99], "11-09": [6.99]}
    assert entry["there"][2]["options"][0]["steps"][0]["dep"] == "2026-11-04T08:00"  # same price as 02:00, but daytime

    # without a bus search the old prices stay and the error is noted
    monkeypatch.setattr(ev, "now_local", lambda: NOW + timedelta(hours=21))
    report = _run(tmp_path, config, no_flights)
    entry = _read(tmp_path)["cel"]
    assert report["failed"] == ["cel"] and "no bus search" in entry["lastError"] and ev.cheapest(entry) == 14.98


def test_flight_events_also_try_a_bus_to_towns_flixbus_serves(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    e = event("a", "2026-11-06", "2026-11-09")
    e["location"]["city"] = "Schnaittach (near Erlangen), Germany"
    _write_events(tmp_path / "events.json", [e])
    calls = []

    async def has_city(name):
        return name == "Erlangen"

    report = _run(tmp_path, config, FakeSearch(_plan(config)), bus_search=rides_between(calls), has_city=has_city)
    assert report["searched"] == ["a"] and {c[1] for c in calls if c[0] == "Zagreb"} == {"Erlangen"}

    async def broken(*_):
        raise RuntimeError("FlixBus is down")

    report = _run(tmp_path, config, FakeSearch(_plan(config)), bus_search=broken, has_city=has_city, max_age_hours=0)
    assert report["searched"] == ["a"] and ev.cheapest(_read(tmp_path)["a"]) == 31  # the flights still count


def test_a_patchy_run_never_replaces_good_prices(tmp_path, config, monkeypatch):
    _write_events(tmp_path / "events.json", [event("a", "2026-11-06", "2026-11-09")])
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _run(tmp_path, config, FakeSearch(_plan(config)))

    patchy = _plan(config, ("out_bus", "back_bus"))
    patchy.searches, patchy.failed_searches = 100, 40
    monkeypatch.setattr(ev, "now_local", lambda: NOW + timedelta(hours=24))
    report = _run(tmp_path, config, FakeSearch(patchy))
    kept = _read(tmp_path)["a"]
    assert report["failed"] == ["a"] and ev.cheapest(kept) == 31 and "40 of 100" in kept["lastError"]
    empty = _plan(config, ())
    _run(tmp_path, config, FakeSearch(empty))
    assert ev.cheapest(_read(tmp_path)["a"]) == 31

    # after three days, what little is known beats prices that old
    monkeypatch.setattr(ev, "now_local", lambda: NOW + timedelta(hours=80))
    report = _run(tmp_path, config, FakeSearch(patchy))
    entry = _read(tmp_path)["a"]
    assert report["searched"] == ["a"] and ev.cheapest(entry) == 85 and "lastError" not in entry
    assert entry["missed"] == "40 of 100 flight searches got no answer"


def test_never_searches_days_already_gone(tmp_path, config, monkeypatch):
    monkeypatch.setattr(ev, "now_local", lambda: NOW)
    _write_events(tmp_path / "events.json", [event("soon", "2026-10-14", "2026-10-15"), event("later", "2026-11-06", "2026-11-09")])
    search = FakeSearch(_plan(config))
    _run(tmp_path, config, search)
    spans = {q.out_date: q for q in search.queries}
    assert spans[date(2026, 10, 14)].days("out")[0] == date(2026, 10, 13)
    assert spans[date(2026, 11, 6)].days("out") == [date(2026, 11, d) for d in (4, 5, 6, 7)]
    assert spans[date(2026, 11, 6)].days("back") == [date(2026, 11, d) for d in (8, 9, 10, 11)]
