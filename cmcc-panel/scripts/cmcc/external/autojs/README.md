# 中国移动每日自动签到 · 10086 Auto Check-in

![Platform](https://img.shields.io/badge/Platform-Android-3DDC84?logo=android&logoColor=white)
![Engine](https://img.shields.io/badge/%E5%BC%95%E6%93%8E-AutoJs6-4479A1)
![Method](https://img.shields.io/badge/%E6%96%B9%E6%A1%88-OCR%E8%A7%86%E8%A7%89%E5%AE%9A%E4%BD%8D-8A2BE2)
![License](https://img.shields.io/badge/License-MIT-orange)

> **中国移动 App（10086）每日自动签到 · 安卓 AutoJs6 脚本**
>
> **China Mobile (10086) daily auto check-in script for Android, powered by AutoJs6.**
>
> 自动领取话费券 / 流量 / 积分 · 纯 UI 模拟点击 · 无需抓包 · 无 Cookie 过期 · OCR 视觉定位

**[English Introduction](#-english-introduction)**

## 项目简介

自动化完成「中国移动」App 的每日签到（签到有礼），自动领取话费券、流量、积分等奖励。

与抓包类签到脚本不同，本项目**不抓包、不存储 Cookie/Token、不存在凭证过期问题**——通过 AutoJs6 在手机本机模拟真人操作：启动 App → 进入签到页 → 点击签到按钮，并以「本月已累计签到次数 +1」验证签到真实生效。

灵感来自 iOS 平台的 [1009394958/10086-checkin](https://github.com/1009394958/10086-checkin)（Quantumult X 版）。该方案依赖圈X 的重写与定时任务能力，无法在安卓使用，本项目是其**安卓等价实现**——如果你正在寻找移动签到的安卓版/Android 替代方案，这就是。

## ✨ 特性

| 特性 | 说明 |
|---|---|
| 🚀 全自动 | 启动 App、跳过开屏广告、进入签到页、点击签到、验证结果一气呵成，全程约 1~2 分钟 |
| 👁 OCR 视觉定位 | 移动 App 的签到按钮是图片/动画渲染（无障碍树中无文字），脚本通过截屏 + OCR 找到「立即签到」并点击 |
| 🎯 双锚点降级 | OCR 或截屏权限不可用时，自动按可见文字（距开始 / 已累计签到）的相对位置换算按钮坐标点击 |
| ✅ 真实验证 | 以「本月已累计签到：N 次 → N+1」作为成功判据，杜绝"假成功"误报 |
| 🛡 稳定性设计 | 多级启动兜底、弹窗自愈、懒加载滚动、防重复运行、全局 6 分钟看门狗 |
| 🔒 零凭证 | 纯 UI 模拟点击，不涉及任何账号凭证的抓取与存储 |

## 🧰 环境要求

| 项目 | 要求 |
|---|---|
| 手机 | Android（在 vivo 真机实测通过） |
| 自动化引擎 | [AutoJs6](https://github.com/SuperMonster003/AutoJs6) v6.7.0+ |
| 目标 App | 中国移动 App，已登录手机号（实测包名 `com.greenpoint.android.mc10086.activity`） |
| OCR | AutoJs6 内置 OCR 模块（若缺失，在 AutoJs6 插件中心安装） |

## 📦 安装

1. 安装 AutoJs6：从 [Releases](https://github.com/SuperMonster003/AutoJs6/releases) 下载 APK（多数手机选 `arm64-v8a`，不确定选 `universal`）；
2. 将 `10086_checkin_autojs6.js` 发送到手机并导入 AutoJs6（文件用其他应用打开 → 选 AutoJs6，或复制到内部存储「脚本」目录后刷新）；
3. 按引导开启**无障碍服务**权限。

## 🚀 使用

### 首次运行

1. 保持手机解锁亮屏，在 AutoJs6 中运行脚本；
2. 运行中会弹出系统「开始截图 / 屏幕录制」授权框（OCR 需要），**点允许**；
3. 等待约 1~2 分钟，看到「✅ 中国移动签到完成」即成功；
4. 到移动 App 签到页核对「本月已累计签到」次数是否 +1。

### 设定每日定时任务

1. AutoJs6 侧边栏 → **定时任务** → 右上角 **+** → 选择本脚本 → 触发方式选「每天」；
2. 时间设在手机通常**已解锁**的时段（无障碍无法解锁带密码的锁屏）；
3. 给 AutoJs6 关闭电池优化 / 允许后台高耗电（vivo：设置 → 电池 → 后台高耗电；其他品牌路径类似）；
4. 次日查看 AutoJs6 日志确认执行结果。

## ⚙️ 工作原理

```text
唤醒屏幕 → 启动中国移动 App（严格校验前台包名，失败自动重试）
  → 跳过开屏广告 → 处理弹窗
  → 回到首页（以"充话费"字样为标志）→ 点击「签到有礼」
  → 进入签到落地页 → 记录「本月已累计签到：N 次」
  → 定位签到按钮（四级策略，逐级降级）：
      1. 无障碍文字查找（应对未来改版回退为文字按钮）
      2. 向下滚动触发懒加载渲染后再查找
      3. 截屏 + OCR 视觉识别「立即签到」 ★ 主路径
      4. 锚点坐标点击（OCR/截屏权限不可用时）
  → 点击按钮 → 处理奖励弹窗
  → 验证：累计签到 N → N+1，或出现成功文案
  → 回到桌面退出
```

## ❓ 常见问题

**Q：为什么不做成抓包 + 云端定时（GitHub Actions / 青龙面板）方案？**
抓包方案的 Cookie 会过期（实测约 1~4 周需重新抓包维护），且把账号凭证放到云端存在泄露风险。本方案每次都是真实打开 App 操作，不存在凭证问题；代价是执行时手机需处于解锁状态。

**Q：为什么需要 OCR？**
实测（贵州移动版 App）签到按钮「立即签到」为图片/动画渲染（按钮上还有来回晃动的"小手"动画），在无障碍节点树中不存在任何文字——纯文字查找永远找不到它，只能靠"看"。

**Q：截屏权限丢失（夜间被系统杀后台）怎么办？**
脚本自动降级为锚点坐标点击：按「距开始」「已累计签到」等可见文字的实测相对位置换算按钮坐标，仍可完成签到，无需人工干预。

**Q：其他机型 / 其他省份的移动 App 能用吗？**
首页「签到有礼」入口与 OCR 视觉定位是通用能力；锚点坐标与具体版本布局相关。目前在 vivo + 贵州移动版实测通过，其他环境如有问题请携带日志反馈。

**Q：签到失败了怎么排查？**
AutoJs6 日志会输出每一步的页面内容诊断。重点看「签到落地页内容」「OCR 相关行」「页面诊断」三处，整理成 issue 反馈即可定位。

## ⚠️ 免责声明

- 本项目为个人兴趣作品，仅用于学习交流自动化技术；
- 自动化操作属于第三方工具行为，可能违反中国移动 App 的服务条款，由此产生的账号风险由使用者自行承担；
- 请勿用于任何商业用途或批量账号操作。

## 🇬🇧 English Introduction

An Android automation script that performs the **daily check-in of the China Mobile (10086) app** automatically, claiming rewards such as phone-bill coupons, data packages and membership points.

Unlike packet-capture based check-in tools, this project **captures no packets and stores no cookies/tokens** — it simply simulates real user actions on your phone via [AutoJs6](https://github.com/SuperMonster003/AutoJs6): launch the app, open the check-in page, tap the button. Success is verified by the monthly accumulated check-in counter increasing.

Since the check-in button is rendered as image/animation (invisible to accessibility services), the script locates it with **on-device OCR** and taps it by coordinates, with an anchor-based coordinate fallback.

Inspired by the iOS Quantumult X version [1009394958/10086-checkin](https://github.com/1009394958/10086-checkin) — this is its Android equivalent.

## 📄 许可证

[MIT](./LICENSE)

## 🙏 致谢

- [1009394958/10086-checkin](https://github.com/1009394958/10086-checkin) — iOS Quantumult X 版签到脚本，本项目的出发点
- [SuperMonster003/AutoJs6](https://github.com/SuperMonster003/AutoJs6) — 安卓平台 JavaScript 自动化引擎

## 🔍 检索关键词 / Search Keywords

中国移动签到 · 移动签到脚本 · 10086签到 · 中国移动APP · 话费券 · 移动积分 · 每日签到 · 安卓自动化 · AutoJs6 · Auto.js · China Mobile check-in · 10086 checkin · autojs script · android automation · daily check-in
