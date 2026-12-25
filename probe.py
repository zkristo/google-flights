"""Temporary: how does Kiwi's MCP server treat a GitHub runner?"""
import asyncio, collections, time
from datetime import date, timedelta
import httpx
from zagflights.providers import KiwiClient
H = "ZAG LJU GRZ TRS VCE TSF VIE BTS BUD BEG ZAD SPU OSI".split()

async def batch(label, conc, gap, retries, day0):
    async with KiwiClient(concurrency=conc) as k:
        c, tries, slow, t0 = collections.Counter(), collections.Counter(), [], time.time()
        gate = asyncio.Lock()
        async def one(o, d, day):
            for n in range(retries + 1):
                async with gate:
                    await asyncio.sleep(gap)
                t = time.time()
                try:
                    r = await k.search(o, d, day)
                    slow.append(time.time() - t); c["ok"] += 1; tries[n] += 1
                    return
                except Exception as e:
                    c[f"{type(e).__name__}: {e}"[:90]] += 1
                    await asyncio.sleep(3 * (n + 1))
            tries["gave up"] += 1
        jobs = [(h, "LYS", day0 + timedelta(days=i)) for h in H for i in range(4)]
        await asyncio.gather(*(one(*j) for j in jobs))
        print(f"\n{label}: conc={conc} gap={gap} jobs={len(jobs)} {time.time()-t0:.0f}s avg-ok={sum(slow)/max(len(slow),1):.1f}s\n  {dict(c)}\n  tries {dict(tries)}", flush=True)

async def main():
    await batch("A as today", 4, 0, 0, date(2027, 4, 12))
    await batch("B with retries", 4, 0, 5, date(2027, 4, 17))
    await batch("C slow", 2, 0.4, 5, date(2027, 4, 22))
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0 Safari/537.36"}, timeout=20) as h:
        r = await h.get("https://www.easyjet.com/api/routepricing/v3/searchfares/GetLowestDailyFares", params={"departureAirport": "VCE", "arrivalAirport": "LYS", "currency": "EUR"})
        print("easyJet", r.status_code, r.text[:200])
asyncio.run(main())
