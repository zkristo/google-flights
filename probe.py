"""Temporary: which steady pace does Kiwi's MCP server accept from a GitHub runner? Stops at the first block."""
import asyncio, sys, time
from datetime import date, timedelta
from zagflights.providers import KiwiClient
H = "ZAG LJU BGY TRS VCE TSF VIE BTS BUD BEG ZAD SPU BLQ".split()
gap = float(sys.argv[1])

async def main():
    log, t0 = "", time.time()
    async with KiwiClient(concurrency=1) as k:
        for i in range(5):
            for h in H:
                t = time.time()
                try:
                    await k.search(h, "LYS", date(2027, 4, 12) + timedelta(days=i)); log += "."
                except Exception as e:
                    log += "B" if "403" in str(e) else "x"
                if log.endswith("B") or log.endswith("xxxxx"):
                    print("stopped:", log); print(f"gap={gap} {len(log)} calls {time.time()-t0:.0f}s"); return
                await asyncio.sleep(max(0, gap - (time.time() - t)))
    print(log); print(f"gap={gap} {len(log)} calls ok={log.count('.')} {time.time()-t0:.0f}s")
asyncio.run(main())
