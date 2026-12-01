#!/bin/bash
# fate-wheel 安装（WSL）。可重复执行；需要 sudo 的步骤会提示。
#   bash setup/install.sh            # 环境 + fw 命令 + 数据库迁移与导入（不装 systemd；前台运行后台用 fw web）
#   bash setup/install.sh --systemd  # 另外安装并（重）启 systemd 服务 fw-daemon（需 /etc/wsl.conf 已启用 systemd）
#                                    # 会停用旧的 Prefect 三服务（fw-prefect-server / fw-prefect-worker / fw-web）
# 盘中（9:15–15:05）不要带 --systemd 执行：重启后台会中断正在运行的时点。
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$HOME/.local/bin:$PATH"
mkdir -p "$HOME/.config/fate-wheel" "$HOME/.local/bin"
[ -f "$HOME/.config/fate-wheel/env" ] || { printf '# FW_LLM_BASE_URL=\n# FW_LLM_MODEL=\n# FW_LLM_API_KEY=\n' > "$HOME/.config/fate-wheel/env"; }
chmod 600 "$HOME/.config/fate-wheel/env"

echo "== 1. Python 环境（uv sync）"
uv sync

echo "== 2. fw 包装命令 → ~/.local/bin/fw"
cat > "$HOME/.local/bin/fw" <<EOF
#!/bin/bash
# fw <子命令>：等价于项目 .venv 下的 python main.py <子命令>（由 setup/install.sh 生成）
export PATH="\$HOME/.local/bin:\$PATH"
cd "$ROOT" || exit 1
exec "$ROOT/.venv/bin/python" main.py "\$@"
EOF
chmod +x "$HOME/.local/bin/fw"
# GPT 兜底（codex_sub）：openai-codex 自带的 codex 二进制链到 ~/.local/bin/codex，用于 codex login --device-auth
CODEX_BIN="$(.venv/bin/python -c 'import codex_cli_bin, os; print(os.path.join(os.path.dirname(codex_cli_bin.__file__), "bin", "codex"))' 2>/dev/null || true)"
[ -x "$CODEX_BIN" ] && ln -sf "$CODEX_BIN" "$HOME/.local/bin/codex"

echo "== 3. 数据库：迁移 + 导入 + 对账"
.venv/bin/python main.py store import
.venv/bin/python main.py store reconcile

if [ "$1" = "--systemd" ]; then
  echo "== 4. systemd 服务 fw-daemon"
  grep -q "systemd=true" /etc/wsl.conf 2>/dev/null || echo "⚠ /etc/wsl.conf 未启用 systemd：加入 [boot] systemd=true 后在 Windows 执行 wsl --shutdown"
  # 旧的 Prefect 三服务：停用（避免两套调度同时跑、重复通知）；单元文件保留到切换观察期结束，回退时 git 切回旧版本再 enable
  for u in fw-web fw-prefect-worker fw-prefect-server; do
    if systemctl is-enabled "$u.service" >/dev/null 2>&1 || systemctl is-active "$u.service" >/dev/null 2>&1; then
      echo "停用旧服务 $u"
      sudo systemctl disable --now "$u.service" || true
    fi
  done
  sudo cp setup/systemd/fw-daemon.service /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable fw-daemon.service
  sudo systemctl restart fw-daemon.service   # 代码更新后重新加载
  for i in $(seq 1 30); do curl -sf http://127.0.0.1:8765/api/health >/dev/null && break; sleep 1; done
  curl -sf http://127.0.0.1:8765/api/health && echo " 后台 ok"
  systemctl --no-pager status fw-daemon | head -15
else
  echo "未装 systemd：前台运行后台 → fw web（Ctrl+C 停止）"
fi
echo "完成。状态：fw ctl status；控制台：fw view"
