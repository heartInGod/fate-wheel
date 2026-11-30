# web/ · 控制台

纯静态页面，无构建步骤：

- `console.html`：页面骨架，引用同目录的 `style.css`、`app.js` 和数据文件 `../data/derived/console.js`。
- `app.js`：页面逻辑（原生 JS）。`style.css`：样式。
- 数据由 Python 侧 `fw console`（`src/fw/console.py`）聚合生成，写到 `data/derived/`：
  - `console.js`：把数据赋给 `window.FW_CONSOLE_DATA`，用 `<script src>` 加载，`file://` 下也能读到；
  - `console.json`：同一份数据，通过 HTTP 访问且 JS 缺失时 `fetch` 回退使用。
  - 两份都含账户 / 持仓隐私数据，`data/` 整体不入库，随时可再生成。

估值分区、政策分、长线建议、归属判断、日志解析等计算全部在 Python 侧完成，前端只负责展示。

## 生成数据

```bash
fw console              # 用现有缓存聚合（约 1~3 秒）
fw console fresh=true   # 先联网重抓一次盘中快照再聚合
```

收盘 flow（工作日 15:05）会自动运行一次。

## 打开

直接双击 `web/console.html` 即可（`file://`）。也可以起本地服务，**必须从项目根目录启动**，`../data/derived/` 的相对路径才能解析：

```bash
python3 -m http.server 8765 --bind 127.0.0.1
# 浏览器打开 http://localhost:8765/web/console.html
```

## 页面功能

顶部 6 个标签页：持仓总览、个股详情、自选股、长线 & 政策、分析日志、操作日志。页面加载后每 30 秒拉取一次腾讯财经实时行情刷新价格（外链 JSONP，与本地数据加载相互独立）。
