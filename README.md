# zagflights ✈️🚌

Find the **cheapest door-to-door trip from Zagreb**, even when that means taking a bus to another airport first, hopping on a cheap flight to another airport, or flying back into a different airport than you left from.

```
🚌 Zagreb → Venice Airport   FlixBus  €20.98
✈ VCE → ATH                 Ryanair  €21
          … holiday …
✈ ATH → BUD                 Wizz Air €44
🚌 Budapest Airport → Zagreb FlixBus  €22.48
```

For a destination and two dates (optionally ± a few days), it:

1. searches one-way flights **from every nearby airport** to the destination and back:
   - Zagreb, Zadar, Split
   - Ljubljana, Trieste, Venice, Treviso, Bologna, Milan Bergamo
   - Vienna, Bratislava, Budapest, Belgrade

   It uses Kiwi.com for all airlines, and reprices **Ryanair, Wizz Air and easyJet flights with the airlines' own fares** (a few € cheaper than Kiwi, up to €15 for easyJet).
2. finds the **cheapest live FlixBus** between Zagreb and each airport that actually fits the flight times (check-in buffer, landing buffer, airport transfer, max 7 h wait);
3. also tries **cheap first hops**: on the travel date, any flight ZAG → X under €50 (e.g. ZAG → Bergamo €19), then X → destination with ≥ 3 h to change. Mirrored on the way back (destination → X, X → ZAG under €50);
4. picks the best outbound and return legs **independently** (open-jaw) and ranks the complete trips by total price, against the "just fly from Zagreb" baseline.

## Install

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Requires Python 3.11+. No API keys needed.

## Use it

### Command line

```bash
zagflights search ATH 2026-11-10 2026-11-15            # exact dates
zagflights search ATH 2026-11-10 2026-11-15 --flex 2   # ±2 days on both dates
zagflights search Barcelona 2026-12-04 2026-12-08 --cabin-bag
zagflights search LON 2026-11-20 2026-11-23 --direct --hubs ZAG,VCE,BUD
```

Useful options:

| Option | What it does |
|---|---|
| `--flex N` | also try ±N days (0–3) around each date; prints a price grid by date |
| `--direct` / `--max-stops N` | non-stop only / limit stops per flight |
| `--cabin-bag`, `--checked-bag` | price flights with bags included |
| `--adults N` | price for N people (flights and buses) |
| `--hubs ZAG,BUD` / `--exclude BEG` | choose which airports to consider |
| `--min-nights N` | minimum nights at the destination |
| `--max-wait H` | max hours between bus and flight, or between two flights (default 7) |
| `--hop-max €` | price cap for the first hop ZAG → X (default 50; `0` turns hops off) |
| `--self-transfer MIN` | minimum time between two separately booked flights (default 180) |
| `--no-direct` | don't check Ryanair/Wizz Air directly (Kiwi prices only) |
| `--overnight-cost €` | add a cost when a wait runs through the night |
| `--wait-cost €` | value your time: € per hour of waiting beyond 3h. Prefers shorter waits; shown totals are still real money |
| `--json` | machine-readable output |
| `--no-cache` | ignore cached prices (they are cached for 1 hour) |

`zagflights hubs` lists the airports and how you reach them.

### Web page

```bash
zagflights serve          # → http://127.0.0.1:8000
```

Same search as the CLI, with a form, result cards, booking links, the date grid and a per-airport summary. There is also a JSON endpoint: `/api/search?dest=ATH&out=2026-11-10&back=2026-11-15&flex=2`.

### Events (BEST Calendar)

```bash
zagflights events data/events.json --out data/flights.json
```

Prices the way to every upcoming event in a [BEST Calendar](https://github.com/zkristo/best-calendar) `events.json`, and the way home, **day by day**, and writes `flights.json`, which the calendar site shows in each event's details.

- **Which events:** in-person events starting tomorrow or later that have either:
  - an `airports` list (e.g. `["ATH"]` or `["BRU", "CRL"]`): searched by bus + flight as above, and by FlixBus all the way when it stops in the event's town or the airport's city (rides up to 24 h); or
  - a `bus` city (e.g. `"Ljubljana"`, `"Budapest"`) for places within easy bus reach: searched by FlixBus alone.

  Deadlines, online events and events with neither field are skipped.
- **Which days:** `there` has the four days you could arrive (two days before the event starts … the day after) and `home` the four days you could leave (the day before it ends … two days after). A day is the date you land there, or the date you set off home. Every way there goes with every way home, and the trip costs their sum.
- **Which options:** up to three per day, cheapest first. A dearer one is only kept when it's at least 90 minutes faster, and a slower one only when it saves at least €1 for each extra hour. When there are more than three, you get the cheapest, the fastest and the best trade between them (`HOUR` = €6 per hour). Setting off or arriving between 00:00 and 06:00 has to be €5 cheaper to win.
- **How often:** an event is searched again when its prices are older than `--max-age-hours` (20) or its dates or airports changed. At most `--limit` (4) events are searched per run, stalest first. An event takes about a minute. Events beyond `--horizon-days` (180) wait.
- **Failures:** the previous prices are kept with a `lastError` note when a search fails, finds nothing, or when more than 15% of the flight searches got no answer (until the old prices are three days old). An entry based on incomplete searches says so in `missed`. Past events are dropped.
- **No-op runs:** if nothing changed, the file isn't rewritten, so there is nothing to commit.
- **Times:** every `dep`/`arr` is local time where it happens. Flight steps also carry `minutes`, the real time in the air (from Kiwi; direct airline fares borrow it from Kiwi's flights on the same route), so a flight into another time zone isn't drawn longer or shorter than it is. It is `null` when no source knows it. A connecting flight lists each take-off and landing in `parts`.

## Customise the airports

```bash
zagflights init-config    # copies the defaults to ~/.config/zagflights/hubs.toml
```

Each airport lists the FlixBus stop(s) near it and the transfer from that stop to the terminal, for example:

```toml
[hubs.BUD]
name = "Budapest"
stops = [
    { flixbus = "Budapest Airport", transfer_min = 5,  transfer_cost = 0 },  # bus straight to the airport
    { flixbus = "Budapest",         transfer_min = 60, transfer_cost = 6 },  # city bus station + 100E bus
]
```

Add a hub with any FlixBus city name; disable one with `enabled = false`. Graz and Osijek are off by default: their fares never beat the airports around them. The `[settings]` block holds:

- the check-in buffer (120 min) and landing buffer (45 min);
- max wait (7 h), overnight cost and wait cost;
- the first-hop cap (€50) and minimum self-transfer (180 min);
- whether to check airlines directly.

Transfer times and costs are **estimates**, so adjust them to how you travel. Zadar and Split only use FlixBus rides; other Croatian bus operators (e.g. Arriva) aren't searched.

## How it works

- **Flights**: `src/zagflights/providers/kiwi.py` calls Kiwi.com's public MCP server (`https://mcp.kiwi.com`, the same one behind the Kiwi connector in Claude) with JSON-RPC `tools/call → search-flight`. Each call returns only the 15 cheapest itineraries, so a search over several days or airports silently drops some of them (Split → Lyon showed €116 instead of €68). There is therefore one call per airport, direction and day, four at a time.
  - Kiwi answers "Something went wrong" when it's busy: the search waits 2, 6, then 12 seconds and tries again. When Kiwi refuses (HTTP 403) or 8 searches in a row get no answer, the rest of the run doesn't ask again.
  - From shared cloud addresses such as GitHub Actions runners, Kiwi stops answering after about ten searches, whatever the pace. Run it from somewhere else.
- **Ryanair direct**: `providers/ryanair.py` uses the fare-finder API behind ryanair.com's fare calendar (`services-api.ryanair.com/farfnd/v4/oneWayFares/{from}/{to}/cheapestPerDay`). It gives the cheapest flight per day with times. Routes come from `ryanair.com/api/views/locate/…/routes`.
- **Wizz Air direct**: `providers/wizz.py` uses the timetable API behind wizzair.com's fare calendar (`be.wizzair.com/{version}/Api/search/timetable`).
  - Prices come in the departure airport's currency (BUD = HUF) and are converted with the **ECB's daily rates** (`providers/fx.py`). Currencies the ECB doesn't publish, e.g. RSD, fall back to Kiwi.
  - Wizz gives no arrival times, so the flight duration is taken from Kiwi when it knows the route; otherwise it is estimated from the distance and shown as `≈`.
  - A Kiwi flight that is the same flight (route + minute + airline) gets the cheaper direct price and the airline's booking link. Direct-only fares are added. With `--cabin-bag/--checked-bag`, direct prices are skipped, because the airlines' base fares exclude bags.
- **easyJet direct**: `providers/easyjet.py` uses the API behind easyjet.com's fare calendar (`easyjet.com/api/routepricing/v3/searchfares/GetLowestDailyFares`), which gives the cheapest flight per day with times. It's only asked about routes where Kiwi found easyJet flying non-stop.
- **Buses (how FlixBus prices are obtained)**: `providers/flixbus.py` calls FlixBus's own public web API, the same one flixbus.com's search page uses.
  - `global.api.flixbus.com/search/autocomplete/cities?q=Zagreb` turns a city name into its ID.
  - `global.api.flixbus.com/search/service/v4/search?from_city_id=…&to_city_id=…&departure_date=DD.MM.YYYY` returns every ride that day, with times, stations, changes and the live price incl. the platform fee.
  - Results are cached for an hour.
- **First hops**: Kiwi is asked "ZAG → Europe under €50, non-stop, one per city" for the travel dates. The 6 cheapest airports are then searched ZAG → X and X → destination and paired with a ≥ 3 h self-transfer. The return direction is mirrored.
- **Planner**: `src/zagflights/planner.py` checks buses only for flights that can still make the top results: the cheapest few per date, plus each airport's cheapest. It then pairs outbound × return legs, where the return must leave after you land, and ranks them.
- A search takes 30–70 s cold and is instant when cached (`~/.cache/zagflights`).

## Caveats

- Kiwi's MCP server and the Ryanair, Wizz Air, easyJet and FlixBus APIs are public but unofficial for this kind of use. They can rate-limit or change without notice. If an airline's API fails, Kiwi's price is used and a warning says so.
- Prices are live snapshots and move quickly; always re-check on the booking page.
- Separate tickets mean **no protection if a bus or flight is late**. Leave buffers (the defaults are 2 h before take-off and 45 min after landing).
- Ryanair's and easyJet's APIs only expose the cheapest flight of each day. Their other flights that day keep Kiwi's price.
- First hops are **separate tickets**: a delayed hop can make you miss the onward flight. That's why there's a 3 h minimum.

## Tests

```bash
pytest
```

Tests cover:

- the planner rules: timing, overnight, open-jaw pairing, pruning, wait cost, first hops, direct pricing;
- the parsers and merging, on recorded Kiwi, FlixBus, Ryanair, Wizz, easyJet and ECB responses;
- the HTTP clients (mocked);
- the CLI and web page;
- the BEST Calendar batch mode (`events`).
