#!/bin/bash
cd /home/fox/projects/fate-wheel-rts
ls data 2>&1 | head -3
/home/fox/projects/fate-wheel/tmp/venv-new/bin/python main.py test > /tmp/rts_test.log 2>&1
grep -E "^[A-Za-z]*(Error|Exception):" /tmp/rts_test.log | sort | uniq -c | sort -rn | head -8
echo "== with data symlink (read-only check, temp)"
ln -s /home/fox/projects/fate-wheel/data data
/home/fox/projects/fate-wheel/tmp/venv-new/bin/python main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -5
rm data
