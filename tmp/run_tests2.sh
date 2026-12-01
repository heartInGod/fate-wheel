#!/bin/bash
set -e
SRC=~/projects/fate-wheel; WT=~/projects/fate-wheel-fix-label
install -m 600 $SRC/config/notify.json $WT/config/notify.json
mkdir -p $WT/data/config
for f in core_sleeves.json policy_signals.json risk_policy.json rules_params.json; do cp -p $SRC/data/config/$f $WT/data/config/$f; done
cd $WT
git status --short
$SRC/.venv/bin/python main.py test > /tmp/fw_fulltest2.log 2>&1 && echo "rc=0" || echo "rc=$?"
grep -E "^Ran|^FAILED|^OK|加载 .* 失败" /tmp/fw_fulltest2.log
grep -E "^(FAIL|ERROR):" /tmp/fw_fulltest2.log | head
echo "## diff"
git diff
