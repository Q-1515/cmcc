"""签到有礼（qwhdmark）：月度签到 + 任务完成 + 领奖。

接口基址 /qwhdhub/api/mark，全部 POST JSON，必带 login-check: 1。
"""
import http.client
import json
import os
import time
import urllib.parse

import cmcc

ID = "qwhd_mark"
TITLE = "签到有礼（月度签到 + 任务）"
ORDER = 1

# 实测可纯接口完成的任务分类：8=福利活动区, 15=提醒订阅类
AUTO_CATEGORIES = {"8", "15"}
# 要「真开一次目标页再领奖」的分类：2=功能体验区, 4=充值类, 10=浏览类
BROWSE_CATEGORIES = {"2", "4", "10"}
BROWSE_DWELL = 6.0        # 页面停留秒数（前编 scanTime 同类逻辑，留 1s 余量）
# 永远过不了、不必浪费请求的：4992 装宽带（04 需真实办理）
BROWSE_SKIP = {"4992"}
# 要「拉起第三方 APP」的分类：6（列如支付宝施肥/快影/京东/美团）
APP_CATEGORIES = {"6"}
DEAD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "data", "qwhd_browse.json")
DEAD_TTL = 3 * 86400      # 同一任务失败后 3 天内不再试


def _dead_load():
    try:
        with open(DEAD_PATH, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _dead_save(d):
    try:
        os.makedirs(os.path.dirname(DEAD_PATH), exist_ok=True)
        with open(DEAD_PATH, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
    except Exception:
        pass


def _wget(url, cookie, referer=None, hop=0):
    """按手机 UA 打一次目标页（只为在服务端留下访问痕迹）。返回 (status, 字节数)。

    只向 10086.cn / cmcc-cs.cn / 139.com 送 Cookie，第三方不泄露登录态。
    """
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    own = host.endswith("10086.cn") or host.endswith("cmcc-cs.cn") or host.endswith("139.com")
    headers = {"User-Agent": cmcc.UA, "Accept": "text/html,application/xhtml+xml,*/*",
               "Referer": referer or "https://wx.10086.cn/"}
    if own and cookie:
        headers["Cookie"] = cookie
    conn = http.client.HTTPSConnection(host, 443, context=cmcc._SSL_CTX, timeout=20)
    try:
        conn.request("GET", u.path + ("?" + u.query if u.query else ""), headers=headers)
        r = conn.getresponse()
        if r.status in (301, 302, 303, 307, 308) and hop < 2:
            loc = r.getheader("Location") or ""
            r.read()
            conn.close()
            if loc:
                nxt = urllib.parse.urljoin(url, loc)
                if nxt.startswith("http"):
                    return _wget(nxt, cookie, url, hop + 1)
            return r.status, 0
        raw = r.read()
        return r.status, len(raw)
    finally:
        conn.close()



def _mark(client):
    return cmcc.get_status(client)


def status(client):
    st = _mark(client)
    nt = st.get("next_target")
    metrics = [
        {"k": "今日签到", "v": "已签到" if st["today_signed"] else "未签到",
         "cls": "ok" if st["today_signed"] else "warn"},
        {"k": "本月已签", "v": "%s 天（累计 %s）" % (st["signed_days"], st.get("accumulateTimes") or "-")},
        {"k": "下一个奖励", "v": ("%s（%s 天，还差 %s）" % (nt["name"], nt["num"], nt["lackDay"])) if nt else "—"},
    ]
    return {"metrics": metrics, "note": "", "done_today": st["today_signed"]}


def _task_sweep(client, steps):
    """遍历 taskList：status=0 且属福利活动区/订阅类 -> finishTask -> getTaskAward。"""
    got = 0
    try:
        r = client.post("/task/taskList")
        tasks = (r.get("data") or {}).get("tasks") or []
    except cmcc.ApiError as exc:
        steps.append("taskList 读取失败: %s" % exc)
        return got
    if not tasks:
        return got

    todo = [t for t in tasks
            if str(t.get("status")) == "0" and str(t.get("taskCategory")) in AUTO_CATEGORIES]
    for t in todo:
        tid, ttype = t.get("taskId"), t.get("taskCategory")
        try:
            fr = client.post("/task/finishTask", {"taskId": tid, "taskType": ttype})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("任务 %s 异常: %s" % (t.get("taskName"), exc))
            continue
        if fr.get("code") != "SUCCESS":
            steps.append("任务 %s 跳过: %s" % (t.get("taskName"), fr.get("msg")))
            continue
        steps.append("完成任务: %s" % t.get("taskName"))
        try:
            ar = client.post("/task/getTaskAward", {"taskId": tid})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("领奖 %s 异常: %s" % (tid, exc))
            continue
        if ar.get("code") == "SUCCESS":
            num = (ar.get("data") or {}).get("awardNum")
            steps.append("领到 %s × %s" % (t.get("taskName"), num or 1))
            got += 1
        else:
            steps.append("领奖 %s: %s" % (tid, ar.get("msg")))
    if not todo:
        steps.append("没有可自动完成的任务")
    return got


def _browse_sweep(client, steps):
    """类别 2/4/10 的「去浏览」任务：真发一次目标页请求 + 停留 -> finishTask -> getTaskAward。

    失败的任务记进 data/qwhd_browse.json，3 天内不再纠缠（避开每天白发请求）。
    """
    cfg = getattr(client, "cfg", None) or {}
    opt = cfg.get("qwhd_browse") or {}
    if not opt.get("enabled", True):
        return 0
    dwell = float(opt.get("dwell", BROWSE_DWELL))
    try:
        r = client.post("/task/taskList")
        tasks = (r.get("data") or {}).get("tasks") or []
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("taskList 读取失败: %s" % exc)
        return 0

    dead = _dead_load()
    now = time.time()
    got = 0
    for t in tasks:
        tid = str(t.get("taskId"))
        cat = str(t.get("taskCategory"))
        name = t.get("taskName")
        if str(t.get("status")) != "0" or cat not in BROWSE_CATEGORIES or tid in BROWSE_SKIP:
            continue
        if now - float(dead.get(tid) or 0) < DEAD_TTL:
            continue
        url = t.get("jumpUrl") or ""
        if url.startswith("http"):
            try:
                st, n = _wget(url, client.cookie, client.referer)
                steps.append("浏览「%s」HTTP %s %d B" % (name, st, n))
            except Exception as exc:
                steps.append("浏览「%s」打不开: %s" % (name, exc))
        time.sleep(dwell)
        try:
            fr = client.post("/task/finishTask", {"taskId": tid, "taskType": cat})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("浏览任务「%s」异常: %s" % (name, exc))
            dead[tid] = now
            continue
        if fr.get("code") != "SUCCESS":
            bmsg = fr.get("msg") or ""
            steps.append("浏览任务「%s」未过: %s" % (name, bmsg))
            # 「app关注公众号特殊处理任务」= 只能走 App 内部渠道，久置
            dead[tid] = now + (DEAD_TTL * 3 if "特殊处理" in bmsg else 0)
            continue
        steps.append("完成任务: %s" % name)
        try:
            ar = client.post("/task/getTaskAward", {"taskId": tid})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("领奖 %s 异常: %s" % (tid, exc))
            continue
        if ar.get("code") == "SUCCESS":
            num = (ar.get("data") or {}).get("awardNum")
            steps.append("领到 %s × %s" % (name, num or 1))
            got += 1
            dead.pop(tid, None)
        else:
            steps.append("领奖 %s: %s" % (tid, ar.get("msg")))
    _dead_save(dead)
    return got


def _app_sweep(client, steps):
    """类别 6（拉起第三方 APP）任务：不用真开 APP，直接调公开回调。

    前端完成这类任务的唯一回调就是 `finishTaskByToken({cToken})` →
    `POST /qwhdhub/api/mark/_pub/task/openFinish {cToken}`（_pub 免登录）。
    cToken 从 `/task/taskInfo {taskId}` 拿。拿到就调，成功再去 getTaskAward。
    失败同样记 dead 表，3 天内不再碰。
    """
    cfg = getattr(client, "cfg", None) or {}
    opt = cfg.get("qwhd_app") or {}
    if not opt.get("enabled", True):
        return 0
    try:
        r = client.post("/task/taskList")
        tasks = (r.get("data") or {}).get("tasks") or []
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("taskList 读取失败: %s" % exc)
        return 0

    dead = _dead_load()
    now = time.time()
    got = 0
    for t in tasks:
        tid = str(t.get("taskId"))
        cat = str(t.get("taskCategory"))
        name = t.get("taskName")
        if str(t.get("status")) != "0" or cat not in APP_CATEGORIES:
            continue
        if now - float(dead.get(tid) or 0) < DEAD_TTL:
            continue
        try:
            info = client.post("/task/taskInfo", {"taskId": tid})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("拉起「%s」taskInfo 异常: %s" % (name, exc))
            dead[tid] = now
            continue
        d = info.get("data") or {}
        token = d.get("cToken") or d.get("taskToken") or ""
        if info.get("code") != "SUCCESS" or not token:
            steps.append("拉起「%s」拿不到 cToken: %s %s" % (name, info.get("code"), info.get("msg")))
            dead[tid] = now
            continue
        try:
            fr = client.post("/_pub/task/openFinish", {"cToken": token})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("拉起「%s」回调异常: %s" % (name, exc))
            dead[tid] = now
            continue
        if fr.get("code") != "SUCCESS":
            msg = fr.get("msg") or ""
            # 服务端说「任务已完成」= 之前已达标，直接去领奖
            if "已完成" in msg:
                steps.append("拉起「%s」已完成，去领奖" % name)
            else:
                steps.append("拉起「%s」未过: %s" % (name, msg))
                # 无签名类任务（21/41，三方带签回传才能过）多搁几天
                dead[tid] = now + (DEAD_TTL * 3 if "签名" in msg else 0)
                continue
        else:
            steps.append("拉起并完成: %s" % name)
        dead.pop(tid, None)
        try:
            ar = client.post("/task/getTaskAward", {"taskId": tid})
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("领奖 %s 异常: %s" % (tid, exc))
            continue
        if ar.get("code") == "SUCCESS":
            num = (ar.get("data") or {}).get("awardNum")
            steps.append("领到 %s × %s" % (name, num or 1))
            got += 1
        else:
            steps.append("领奖 %s: %s" % (tid, ar.get("msg")))
    _dead_save(dead)
    return got


def run(client):
    steps = []
    prizes = []
    st = _mark(client)
    today = st["today"]

    if st["today_signed"]:
        steps.append("今日已签到，跳过签到")
    else:
        r = client.post("/mark31/domark", {"date": today})
        code, stt, msg = r.get("code"), r.get("status"), r.get("msg")
        if code == "SUCCESS":
            steps.append("签到成功（%s）" % (msg or "ok"))
            prizes += cmcc._claim_awards(client, (r.get("data") or {}).get("taskAwardChance"), steps)
        elif stt == "HAVE_MARKED":
            steps.append("今日已签到（HAVE_MARKED）")
        else:
            raise cmcc.ApiError("签到失败: %s / %s / %s" % (code, stt, msg))

    # 补一次机会查询，避免上次签到中断时漏领
    try:
        ch = client.post("/mark31/taskAwardChance")
        if ch.get("code") == "SUCCESS" and ch.get("data"):
            prizes += cmcc._claim_awards(client, ch.get("data"), steps)
    except cmcc.AuthError:
        raise
    except cmcc.ApiError as exc:
        steps.append("机会查询跳过: %s" % exc)

    got_t = 0
    got_t += _task_sweep(client, steps)
    got_t += _browse_sweep(client, steps)
    got_t += _app_sweep(client, steps)

    st2 = _mark(client)
    nt = st2.get("next_target")
    metrics = [
        {"k": "今日签到", "v": "已签到" if st2["today_signed"] else "未签到",
         "cls": "ok" if st2["today_signed"] else "warn"},
        {"k": "本月已签", "v": "%s 天（累计 %s）" % (st2["signed_days"], st2.get("accumulateTimes") or "-")},
        {"k": "下一个奖励", "v": ("%s（%s 天，还差 %s）" % (nt["name"], nt["num"], nt["lackDay"])) if nt else "—"},
        {"k": "任务领奖", "v": "%d 个" % got_t, "cls": "ok" if got_t else ""},
    ]
    return {"ok": True, "msg": "；".join(steps[:6]) or "完成", "steps": steps,
            "prizes": prizes, "metrics": metrics, "done_today": st2["today_signed"]}
