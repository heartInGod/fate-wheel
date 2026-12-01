#!/bin/bash
cd /home/fox/projects/fate-wheel
P=tmp/venv-new/bin/python
$P main.py test 2>&1 | grep -E "^(Ran|OK|FAILED)|(FAIL|ERROR):" | tail -20
/usr/bin/time -f "once %es" $P main.py monitor once > tmp/sp/once2.json 2>tmp/sp/once2.err; tail -1 tmp/sp/once2.err
$P -c "import json;d=json.load(open('tmp/sp/once2.json'));print(d['sampled'], d['errors'], sorted({r['flow'] for r in d['stocks']}))"
