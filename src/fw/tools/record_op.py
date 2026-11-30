#!/usr/bin/env python3
"""记录一笔实际成交到 fw.db（operations 表）。

用法：
  fw record-op 买入 600353 500 19.80
  fw record-op 卖出 600353 1000 19.50 --note 止损
  fw record-op 买入 0100.HK 10 160.0 --date 2026-11-27 --time 10:15

参数：
  操作   买入/卖出（含 买/卖/申购/赎回/增持/减持）
  代码   600353 / sh600353 / 159813 / 0100.HK / 00100
  数量   股数
  价格   成交价
  --note 备注（可选）
  --date YYYY-MM-DD（可选，默认今天）
  --time HH:MM（可选，默认当前时间）
  --advice 建议 ID（可选，关联后累计到该建议的已成交数量）
  --force 卖出时不校验可卖数量（补录已发生、但持仓快照还没更新的真实成交）

记录后可用数量由 fw.sources.ops 按 T+1 规则自动推导；持仓数量的券商快照仍需用
`fw store holding set 代码 --shares 数量 --available 可用 --base-date 日期` 同步。
"""
import datetime
import sys

_SELL = ("卖", "赎回", "减持")


def _opt(args, name):
    if name in args:
        i = args.index(name)
        v = args[i + 1] if i + 1 < len(args) else None
        del args[i:i + 2]
        return v
    return None


def main():
    from fw.store import db, ledger
    args = sys.argv[1:]
    note, when, day, advice = _opt(args, "--note"), _opt(args, "--time"), _opt(args, "--date"), _opt(args, "--advice")
    force = "--force" in args
    if force:
        args.remove("--force")
    if len(args) < 4:
        print(__doc__)
        sys.exit(1)

    op, code_raw, qty_s, price_s = args[:4]
    try:
        qty, price = float(qty_s), float(price_s)
    except ValueError:
        sys.exit("数量和价格必须是数字")
    side = "sell" if any(w in op for w in _SELL) else "buy"
    day = day or datetime.date.today().isoformat()
    tm = when or datetime.datetime.now().strftime("%H:%M")

    with db.session() as conn:
        try:
            rid = ledger.add_operation(conn, trade_date=day, trade_time=tm, side=side, code=code_raw, qty=qty, price=price,
                                       note=note or None, advice_id=advice, by="record-op", check_available=not force)
        except ValueError as e:
            sys.exit(f"未记录：{e}")
        row = db.one(conn, "SELECT * FROM operations WHERE id=?", (rid,))
        held = db.one(conn, "SELECT shares, base_date FROM holdings WHERE code=?", (row["code"],))

    print(f"✅ 已记录 #{rid} {row['trade_date']} {tm} {row['op_text']} {row['name'] or row['code']} {qty:g} 股 @ {price:g}"
          + (f"（{note}）" if note else ""))
    if held:
        print(f"   提示：券商持仓变化后用 fw store holding set {row['code']} --shares 新数量 --available 可用 --base-date 日期 "
              f"同步快照（当前 {held['shares']:g}，基准日 {held['base_date'] or '-'}）")
    else:
        print(f"   提示：{row['code']} 还不在持仓表，新建仓后用 fw store holding set {row['code']} --shares 数量 --cost 成本 "
              f"--market 市场 --base-date 日期 登记")


if __name__ == "__main__":
    main()
