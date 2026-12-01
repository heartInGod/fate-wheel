cd /home/fox/projects/fate-wheel-noprefect
grep -n "def run_start\|def run_end\|def runs_on" -A14 src/fw/store/records.py | head -70
echo ----LOGROLL
sed -n 1,110p src/fw/util/logroll.py
echo ----COMMON
grep -n "def system_config\|FW_SYSTEM_CONFIG\|^ROOT\|^TZ\|def now\|def iso\|def dumps\|def is_shadow\|def load_json\|def write_json_atomic\|CONFIG_DIR\|def append_text\|def today_str" -A3 src/fw/common.py | head -90
