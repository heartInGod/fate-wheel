import sys, sqlite3, datetime as dt
con = sqlite3.connect("data/fw.db")
rows = con.execute("SELECT run_id, started_at, ended_at, status FROM job_runs WHERE flow='intraday' AND started_at >= '2026-11-24' AND ended_at IS NOT NULL ORDER BY started_at").fetchall()
ds = []
for r in rows:
    try:
        d = (dt.datetime.fromisoformat(r[2]) - dt.datetime.fromisoformat(r[1])).total_seconds()
    except Exception:
        continue
    if r[3] == "completed":
        ds.append(d)
ds.sort()
print("n", len(ds), "p50", ds[len(ds)//2] if ds else None, "p90", ds[int(len(ds)*0.9)] if ds else None, "max", ds[-1] if ds else None)
print(con.execute("SELECT status, count(*) FROM job_runs WHERE flow='intraday' AND started_at >= '2026-11-24' GROUP BY status").fetchall())
