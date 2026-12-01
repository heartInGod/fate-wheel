import sys, time, json, traceback
sys.path.insert(0, "src")
from fw.store import ledger
from fw.sources import quotes, capital, sector_flow, market_flow

hold = [str(r["code"]) for r in ledger.holdings_rows(derive=False)]
watch = [str(r["code"]) for r in ledger.watchlist_rows()]
codes = list(dict.fromkeys(hold + watch))
print("holdings", len(hold), "watch", len(watch), "total", len(codes))

def t(label, fn, *a, **kw):
    t0 = time.time()
    try:
        r = fn(*a, **kw)
        n = len(r) if hasattr(r, "__len__") else "-"
        s = json.dumps(r, ensure_ascii=False, default=str)[:260]
        print(f"OK   {label:32s} {time.time()-t0:6.2f}s n={n} {s}")
    except Exception as e:
        print(f"FAIL {label:32s} {time.time()-t0:6.2f}s {type(e).__name__}: {str(e)[:160]}")

t("realtime_quotes(all)", quotes.realtime_quotes, codes)
t("index_quotes", quotes.index_quotes)
t("em_fund_flow_realtime(all)", capital.em_fund_flow_realtime, codes)
t("fund_flow_realtime(hold)", capital.fund_flow_realtime, hold)
t("sina_fund_flow_daily(1 stock)", capital.sina_fund_flow_daily, hold[0], 1)
t("sector_flow.realtime(industry)", sector_flow.realtime, "industry")
t("market_flow.turnover", market_flow.turnover)
t("market_flow.breadth", market_flow.breadth)
t("market_flow.main_flow", market_flow.main_flow)
