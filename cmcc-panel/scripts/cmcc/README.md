# scripts/cmcc — 自建 9 个活动模块（从 cmcc-signin 迁入）

面板卡片分组：**自建 · 签到抽奖**（`config/tasks.json` 里 `group: "signin"`）。

## 文件

| 文件 | 作用 |
| --- | --- |
| `run_task.py` | 适配器：`run_task.py <task_id> [<task_id>…] \| all`，import `signin/tasks/*`，跑 `run()`，打 `[[PRIZE]]` / `[[SUMMARY]]` |
| `seckill_wed.py` | 周三 08:00 秒杀（校时 → 整点前 0.3s 发起 `seckill_claim`） |
| `seckill_hs.py` | 周六 10/12/14 点秒杀（预检游戏币 → 整点前 0.25s 首发，每 4s 重试，最多 6 轮） |
| `signin/cmcc.py` | HTTP 客户端（Cookie 桶 / 自动续期 / SELEVEL=0） |
| `signin/tasks/` | 9 个活动模块：qwhd_mark · wedrecharge · aimfamily · zhouzhou · qiri · rrllh · huashi · xyzz · wljxmh |
| `signin/wasm/` | `coc.mjs` 等（`qiri` 的 `clockIn` 信封用，node 子进程调用） |

## 凭证与配置

- 全部 Cookie / biz_token / 浏览任务缓存都在 **`data/cmcc/config.json`**（`data/` 已 gitignore）。
  可用环境变量 `CMMC_CFG` 指向别的路径。
- 面板的「账号」页对这批卡片无意义（`requires: []` / `per_account: false`，账号标签显示「通用」）。

## 面板 cron（已写入 `data/panel.db`）

| 任务 | cron | 下次 |
| --- | --- | --- |
| 9 张日常卡 | `5 7 * * *` | 每天 07:05 |
| `seckill_wed` | `58 7 * * 3` | 周三 07:58 起跑 |
| `seckill_hs_1000/1200/1400` | `57 9 / 11 / 13 * * 6` | 周六对应时点 |

`max_workers = 1`（模块共用一份 config.json，必须串行）。

## 访问

- 面板：`http://47.102.142.90:50013/`（frp → 本机 8899）
- 已设 `api_token`；页面「设置 → 服务连接 → 接口令牌」填一次即可（存 localStorage）。
- `allowed_origins` 已加 `http://47.102.142.90:50013`、`http://127.0.0.1:8899`、`http://192.168.8.111:8899`。
