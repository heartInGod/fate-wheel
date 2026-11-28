#!/bin/bash
# fate-wheel 后台 Agent 系统安装（WSL）。需要 sudo 的步骤会提示；可重复执行。
#   bash setup/agent_system/install.sh            # 环境 + 数据库 + Prefect 初始化 + 注册部署（不装 systemd）
#   bash setup/agent_system/install.sh --systemd  # 另外安装并启用 systemd 服务（需 /etc/wsl.conf 已启用 systemd）
set -e
ROOT=/home/fox/projects/fate-wheel
cd "$ROOT"
export PATH="$HOME/.local/bin:$PATH"
export PREFECT_HOME=$HOME/.fate-wheel/prefect
export PREFECT_API_URL=http://127.0.0.1:4200/api
mkdir -p "$PREFECT_HOME" "$HOME/.config/fate-wheel"
[ -f "$HOME/.config/fate-wheel/env" ] || { printf '# FW_LLM_BASE_URL=\n# FW_LLM_MODEL=\n# FW_LLM_API_KEY=\n' > "$HOME/.config/fate-wheel/env"; }
chmod 600 "$HOME/.config/fate-wheel/env"

echo "== 1. Python 环境（uv sync）"
uv sync

echo "== 2. 数据库：迁移 + 从 CSV 导入 + 对账"
.venv/bin/python main.py store import
.venv/bin/python main.py store reconcile

if [ "$1" = "--systemd" ]; then
  echo "== 3. systemd 服务"
  grep -q "systemd=true" /etc/wsl.conf 2>/dev/null || echo "⚠ /etc/wsl.conf 未启用 systemd：加入 [boot] systemd=true 后在 Windows 执行 wsl --shutdown"
  sudo cp setup/agent_system/systemd/fw-prefect-*.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now fw-prefect-server.service
fi

echo "== 4. 等待 Prefect server"
if ! curl -sf http://127.0.0.1:4200/api/health >/dev/null; then
  if [ "$1" != "--systemd" ]; then
    nohup .venv/bin/prefect server start --host 127.0.0.1 --port 4200 > "$PREFECT_HOME/server.log" 2>&1 &
  fi
  for i in $(seq 1 60); do curl -sf http://127.0.0.1:4200/api/health >/dev/null && break; sleep 2; done
fi
curl -sf http://127.0.0.1:4200/api/health && echo " server ok"

echo "== 5. work pool / 全局并发 / 部署"
.venv/bin/prefect work-pool inspect fw-local >/dev/null 2>&1 || .venv/bin/prefect work-pool create fw-local --type process
.venv/bin/prefect gcl inspect net >/dev/null 2>&1 || .venv/bin/prefect gcl create net --limit 1
.venv/bin/python main.py flows deploy

if [ "$1" = "--systemd" ]; then
  sudo systemctl enable --now fw-prefect-worker.service
  systemctl --no-pager status fw-prefect-server fw-prefect-worker | head -20
else
  echo "未装 systemd：手动启动 worker → PREFECT_HOME=$PREFECT_HOME .venv/bin/prefect worker start --pool fw-local --type process"
fi
echo "完成。状态：.venv/bin/python main.py ctl status"
