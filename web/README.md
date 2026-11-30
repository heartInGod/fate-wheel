# web/ · 控制台

纯静态页面 + 原生 JS，无构建步骤，由后台 fw-daemon 内的网页服务（`src/fw/webapp.py`，http://localhost:8765）提供：

- `console.html`：页面骨架，引用同目录的 `style.css`、`app.js`、`settings.js`。
- `app.js`：持仓总览 / 股市追踪 / 分析日志 / 操作日志。
- `settings.js`：服务运维（触发 flow、重启服务）与系统配置（编辑配置文件）。

## 数据

前端不读任何本地文件，全部经 HTTP 接口向后端取数；后端每次请求现读台账、`data/fw.db`、缓存与日志（`src/fw/console.py`，只读本地、不联网，每个页签几十毫秒）：

| 接口 | 内容 |
|---|---|
| `GET /api/console/portfolio` | 账户、行情快照、大盘脉搏、两仓、持仓（日 K / 资料 / 公告 / 前提）、候选区 |
| `GET /api/console/watch` | 自选股 |
| `GET /api/console/core` | 长线 & 政策（core_auto.json + 最新政策报告） |
| `GET /api/console/logs` | 分析日志与提醒 |
| `GET /api/console/operations` | 成交记录 |

每个响应带 ETag。页面启动时取全部页签；之后切换页签、点「刷新」、以及每分钟一次，带 `If-None-Match` 重新请求当前页签用到的数据，后端返回 304 就不重画。估值分区、政策分、归属判断、日志解析等计算全部在 Python 侧完成，前端只负责展示。

## 打开

```bash
fw start   # 启动后台 fw-daemon（含控制台网页）
fw view    # 用默认浏览器打开 http://localhost:8765/web/console.html
```

不经网页服务直接双击 html 只显示提示（没有数据）。

## 页面功能

顶部 6 个标签页：持仓总览、股市追踪、分析日志、操作日志、服务运维、系统配置。股市追踪（`#track`）把原来的个股详情、自选股、长线 & 政策合成一页：一张总表列出持仓和自选（同一只只出现一行，可按长线 / 交易 / 待观察 / 自选 / 建议买入 / 政策相关筛选），点一行在右侧抽屉看个股详情（`#track/<代码>`，‹ › 切换、Esc 关闭）；下方是近期动态（自选信号 + 公告）、行业景气与政策事件、政策信号报告。页面加载后每 30 秒拉取一次腾讯财经实时行情刷新价格（外链 JSONP，与后端数据接口相互独立）。
