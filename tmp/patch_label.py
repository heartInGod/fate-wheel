import pathlib, sys

WT = pathlib.Path("/home/fox/projects/fate-wheel-fix-label")


def patch(rel, old, new):
    p = WT / rel
    s = p.read_text(encoding="utf-8")
    n = s.count(old)
    if n != 1:
        sys.exit(f"{rel}: 期望命中 1 处，实际 {n} 处")
    p.write_text(s.replace(old, new), encoding="utf-8")
    print("patched", rel)


patch("src/fw/monitor.py",
      '        e["held"] = None if e.get("held") is None else bool(e["held"])\n    info.update(',
      '        e["held"] = None if e.get("held") is None else bool(e["held"])\n'
      '        e["label"] = LABELS.get(e["rule"], e["rule"])   # 库里不存 label，按规则补回（should_fire / 盘中上下文要用）\n'
      '    info.update(')

patch("src/tests/test_fw_monitor.py",
      '        self.assertEqual(len(mon2.pending), 1)                       # 还没被分析带走 → 恢复为待处理\n',
      '        self.assertEqual(len(mon2.pending), 1)                       # 还没被分析带走 → 恢复为待处理\n'
      '        self.assertEqual(mon2.pending[0]["label"], M.LABELS["accumulation"])   # label 不入库，恢复时补回\n'
      '        ok, why = M.should_fire(at(30), cfg, mon2.pending, last_analysis_at=None, next_fixed=None,\n'
      '                                signal_runs=0, busy=False, paused=False)\n'
      '        self.assertEqual((ok, why), (True, f"测试股 {M.LABELS[\'accumulation\']}"))   # 恢复的事件能直接拉起分析\n')

patch("docs/data_sources.md",
      "每次请求现读 `data/fw.db`、",
      "每次请求现读业务库（`db_path`，默认 `~/db/fate-wheel/fw.db`）、")

patch("web/README.md",
      "后端每次请求现读台账、`data/fw.db`、缓存与日志",
      "后端每次请求现读业务库（`db_path`，默认 `~/db/fate-wheel/fw.db`，含台账）、缓存与日志")
