# CMCC Automation Hub · 中国移动活动自动化整合版

把三个同源仓库整合到一个项目：**网页自托管 + 全套 CLI 活动脚本 + 自动现签会话 + iPhone 流量 Widget**。

| 来源 | 贡献 |
| --- | --- |
| [yupaiLy/cmcc-auto-checkin](https://github.com/yupaiLy/cmcc-auto-checkin) | 活动脚本基线：签到、周三拼图、评价、秒杀、话费、AI豆苗、AI豆兑券、辽宁活动 |
| [mli84/cmcc-auto-checkin](https://github.com/mli84/cmcc-auto-checkin) | `cmcc_session.py` 自动现签/免保活、`cmcc_flow.py` + `flow.js` 流量 Widget、GitHub Actions 模板凭证 |
| [Rain520/cmcc-daily](https://github.com/Rain520/cmcc-daily) | Flask + SQLite 自托管网页、独立任务计划、执行记录、加密备份、Docker 部署 |

整合基线为 Rain520 `1.6.10`；详细改动映射见 [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md)。

## 功能一览

| 能力 | 脚本 | 网页任务 | 说明 |
| --- | --- | --- | --- |
| 每日签到 | `cmcc_sign.py` | 每日签到 | 签到 + 累计/连签奖励，可勾选 AI豆任务/拓展活动 |
| 周三充值日 | `cmcc_wed.py` | 周三拼图 | 任务 → 抽拼图 → 集齐领券，含 08:00 秒杀 |
| 评价有礼 | `cmcc_rate.py` | 评价有礼 | 按周幂等满分评价，兑换需在 CLI 执行 |
| 话费余额 | `cmcc_fee.py` | 话费查询 | 需单独的充值页会话 Cookie |
| 假期秒杀 | `cmcc_seckill.py` | 独立「秒杀任务」页 | 校时 + 多账号并行抢券 |
| AI豆苗 | `cmcc_seed.py` | **AI豆苗** | 签到/浏览/直播/分享 + 领阳光值，凭证自动现签 |
| AI豆兑券 | `cmcc_gold.py` | **AI豆兑券** | 5→2→1.5→1 元话费券顶格兑换 |
| 辽宁领券 | `liaoning/liaoning.py` | **辽宁领券** | 辽宁号码充值先领券抽奖（[活动说明](docs/liaoning.md)） |
| 流量 Widget | `cmcc_flow.py` + `flow.js` | 否（Mac/iOS 专用） | iPhone 桌面显示余量、各流量包与有效期 |
| 会话恢复 | `cmcc_session.py` | 自动调用 | autoLogin 现签新会话，模板 `t` 约 30 天有效 |

> 三个新增活动（AI豆苗 / AI豆兑券 / 辽宁领券）可独立设置计划与手动执行，但不纳入「一键执行」批量范围，避免误消耗活动次数。

## 界面预览

宽屏使用左侧导航，手机窄屏自动切换为底部导航；截图取自示例数据，手机号中间四位已隐藏。

| 账号总览 | 执行记录 |
| --- | --- |
| ![账号总览](docs/images/dashboard-accounts.png) | ![执行记录](docs/images/dashboard-history.png) |
| <img src="docs/images/dashboard-accounts-mobile.jpg" width="260" alt="手机端账号总览"> | <img src="docs/images/dashboard-history-mobile.jpg" width="260" alt="手机端执行记录"> |
| 手机 · 账号总览 | 手机 · 执行记录 |

## 运行方式

### 方式一：Docker 网页应用（推荐）

```bash
cp .env.example .env          # 设置 CMCC_WEB_PASSWORD，留空则首次启动为 123456
docker compose up -d --build
```

访问 `http://localhost:8080`，登录后逐个添加账号、开启任务计划。数据（账号、凭证、计划、记录、日志）保存在数据卷中。

- NAS / 远程访问：`compose.fn.yaml`（飞牛）或 `.env` 中设置 `CMCC_BIND_ADDRESS=0.0.0.0`、`CMCC_WEB_PORT=8080`。
- `compose.image.yaml` / `compose.fn.yaml` 默认引用上游已发布镜像，**不含本整合版新增功能**；要使用整合版请始终用 `compose.yaml` 本地构建，或自行构建并发布镜像后设置 `CMCC_IMAGE`。
- 审核预览（虚构数据、不联网）：`docker compose -f compose.preview.yaml up -d --build`，访问 `http://<局域网IP>:18081`。

网页端管理密码、备份迁移、Webhook（企业微信/钉钉/飞书）、通知测试、执行记录筛选等能力沿用 Rain520 的实现，详见 [原版说明](docs/UPSTREAM_README.md)。

### 方式二：本机 CLI

```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config/config.example.json config.json      # 填入手机号与 app_token
python cmcc_sign.py --dry-run                  # 先只查状态
python cmcc_sign.py --tasks --games --seed --gold --delay 600
python cmcc_wed.py && python cmcc_rate.py --exchange
python cmcc_gold.py && python cmcc_seed.py
python liaoning/liaoning.py                    # 仅辽宁号码
```

单独运行某账号时用 `--config 另一份.json`；凭证缓存按完整手机号散列隔离，不会串号。

### 方式三：GitHub Actions

复制 `.github/workflows/cmcc.yml` 即可（已随仓库提供）。在仓库 Secrets 配置：

| Secret | 说明 |
| --- | --- |
| `CMCC_APP_TOKEN` / `CMCC_PHONE` | 抓包取得的票据与手机号（必填） |
| `CMCC_PROVINCE_CODE` / `CMCC_CITY_CODE` | 省市编码，默认 731/0731 |
| `CMCC_SESSION_TEMPLATE` | `python cmcc_session.py --print-template` 的输出，用于会话过期后自动现签 |
| `CMCC_BARK_URL` | 可选推送地址 |

Actions 的 cron 精度不是问题：现签方案不需要保活。话费查询（`cmcc_fee.py`）因会话约 180 秒有效，只能抓完立刻本地执行，不放进定时任务。

## 凭证与自动恢复

1. App 开启 HTTPS 抓包，找到 `wx.10086.cn/qwhdsso/appTokenLogin` 的 POST，复制请求体 `token` 到 `app_token`，同时抄下 `provinceCode` / `cityCode`。
2. `app_token` 里的 JSESSIONID 闲置约 1~3.5 小时会被回收。脚本在登录失败时用 `cmcc_session.py` 的 `autoLogin` **现签新会话**自动恢复，无需常驻保活、无需人工重抓。
3. 现签依赖抓包提取的模板。独立命令行存为 `.cmcc_session_<尾号>.json`（已 gitignore）；网页/容器任务存到数据卷 `session/`；Actions 用 Secret 字符串。

```bash
python cmcc_session.py --har ~/Desktop/capture.har   # 从 HAR 提取模板
python cmcc_session.py --print-template              # 导出给 Actions Secret
python cmcc_session.py --show                        # 查看会话剩余有效期
python cmcc_session.py --self-test                   # 离线自检加密链路
```

**唯一必须人工重抓的情况**：模板里的 `t`（一键登录票据）约 30 天到期，或 App 内重新登录导致 `t` 作废。此时重抓 `uamonekeylogin` 并 `--har` 导入。现签有严格限频与风控静默（8 小时复用、最小间隔 10 分钟、命中 `214100/214103` 静默 2~24 小时），不要高频重试。

## iPhone 流量 Widget

`cmcc_flow.py` 抓取套餐余量并写入 Scriptable 的 iCloud 目录，`flow.js` 渲染小组件；只统计通用流量，按真实扣缴顺序排列。

```bash
python cmcc_flow.py --self-test        # 离线解析自检
python cmcc_flow.py --dry-run          # 真抓一次，只打印
python cmcc_flow.py --install-launchd  # 每 15 分钟刷新，00:00-07:00 跳过
```

iPhone 安装 Scriptable，添加小组件后 Script 选 `flow.js`、Parameter 填手机尾号。Mac 每轮会自动同步 `flow.js` 并写入带时间戳的快照，规避 iCloud 原地覆盖导致手机读到 0 字节的问题。完整口径与排障见 [原版说明](docs/FLOW_NOTES.md)。

## 配置字段

`config.json` 字段可被同名环境变量覆盖：

| 字段 | 说明 |
| --- | --- |
| `app_token` / `phone` | 必填，抓包获取 |
| `province_code` / `city_code` | 默认 731 / 0731 |
| `fee_session_cookie` | 话费查询专用，充值页 `jsessionid-cmcc` 的值 |
| `coc3_ticket` | AI豆苗手工凭证；通常无需配置（自动现签） |
| `session_template` | autoLogin 明文模板对象；CLI 可用，Actions 用 `CMCC_SESSION_TEMPLATE` |
| `serverchan_sendkey` / `bark_url` / `webhook_url` / `webhook_token` | 通知渠道 |

网页账号配置保存在数据库，不继承宿主机的 `CMCC_*` 账号变量。

## 本地验证

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
python -m cmcc_app check-config
```

`tests/test_integration.py` 覆盖会话状态目录隔离、结果标记不污染主签到、任务注册表一致性、模板凭证读取与推送摘要。

## 来源与差异

以 Rain520 网页应用为底座，移植 mli84 的会话/流量/新增活动脚本，并把新活动接入网页任务计划与统一结果协议；Rain520 深度改造过的 5 个脚本保持原行为，仅叠加自动现签、推送摘要与 `--seed/--gold` 串联。三个来源均未在仓库中声明开源许可证，本整合版同样不替上游声明许可证。原免责声明保留，活动接口可能随运营调整失效，本项目与中国移动官方无关。
