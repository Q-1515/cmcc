"""coc3 cmpp-manage 网关通用抽奖助手（幸运转转赚 / 网龄惊喜礼 共用）。

实测结论（2026-12-24）：
  * 抽奖接口在 H5 端带了 wasmParams + gr-risk-p3 风控头，但不带也能进业务层：
    无次数时直接回 {"code":"-61004","msg":"您已经没有抽奖次数..."}，不是风控拦截，
    所以这里只带 phone + Cookie 两个身份头，与 zhouzhou 同一套。
  * 网关响应混用两套字段：{"code":"200","data":...} 与 {"resultCode":0,"msg":"success"}，
    判定统一看 code / resultCode / success。
  * 抽中后还要再调一次 lottery/receivePrize，把 lotteryRecord 放进 serialNumbers 才真正发券。
"""
import time
import uuid

import cmcc

HOST = "dev.coc.10086.cn"
BASE = "/coc3/coc3-market-activity/cmpp-manage"
XRW = "com.cqmc.client"

OK_CODE = ("0", "200", "60000")


def headers(client):
    cfg = getattr(client, "cfg", None) or {}
    cookie = cfg["cookie_coc"] if "cookie_coc" in cfg else ""
    phone = cfg["biz_token"] if "biz_token" in cfg else ""
    if not cookie or not phone:
        raise cmcc.AuthError("缺少 cookie_coc / biz_token，需要重新抓包")
    return {"Cookie": cookie, "phone": phone,
            "Origin": "https://dev.coc.10086.cn",
            "Accept": "application/json, text/plain, */*"}


def ok(r):
    return str(r.get("code")) in OK_CODE or r.get("resultCode") == 0 or bool(r.get("success"))


class Shop:
    """一个 activityId 一个实例：remain / tasks / visit / lottery / receive。"""

    def __init__(self, client, act, channel, page_url, referer, wtac="", name=""):
        self.client = client
        self.act = act
        self.channel = channel
        self.page_url = page_url
        self.referer = referer
        self.wtac = wtac
        self.name = name or str(act)

    def post(self, path, payload):
        try:
            r = self.client.post(path, payload, base=BASE, referer=self.page_url, xrw=XRW,
                                 host=HOST, extra=headers(self.client))
        except cmcc.ApiError as exc:
            raise cmcc.ApiError("%s %s: %s" % (self.name, path, exc)) from exc
        msg = str(r.get("msg") or r.get("message") or "")
        codes = {str(r.get("code")), str(r.get("resultCode")), str(r.get("resultCode") if r.get("resultCode") is not None else "")}
        if codes & {"401", "403", "GOTO_LOGIN"}:
            raise cmcc.AuthError("Cookie 已失效（%s），需要重新抓包" % msg)
        if "-516" in codes:
            raise cmcc.AuthError("登录票据已失效（-516），需要重新抓包")
        return r

    def remain(self):
        r = self.post("/lottery/residueLotteryCount", {"activityId": self.act})
        data = r.get("data")
        if isinstance(data, dict):
            for k in ("remainNum", "residueCount", "residueLotteryCount", "count", "num"):
                if k in data:
                    data = data.get(k)
                    break
            else:
                data = 0
        try:
            return int(data or 0)
        except (TypeError, ValueError):
            return 0

    def tasks(self, task_ids, scene=1):
        r = self.post("/task/getTaskList", {"taskIdList": list(task_ids), "scene": scene,
                                            "moduleSource": 0, "queryType": 0})
        if r.get("resultCode") != 0:
            raise cmcc.ApiError("getTaskList 失败: %s %s" % (r.get("resultCode"), r.get("msg")))
        return (r.get("data") or {}).get("taskQueryTimeVOS") or []

    def todo(self, task_ids, scene=1):
        out = []
        for t in self.tasks(task_ids, scene):
            done = int(t.get("completedNum") or 0)
            total = int(t.get("totalNum") or 1)
            if done < total:
                out.append(t)
        return out

    def visit(self, payload):
        return self.post("/task/visit", payload)

    def lottery(self):
        """抽一次。返回 (中奖名, lotteryRecord, 原始响应)；未中奖时中奖名为空。"""
        r = self.post("/lottery/lottery", {
            "activityId": self.act, "channelNo": self.channel, "referer": self.referer,
            "wtAc": self.wtac, "wtAcId": str(uuid.uuid4()), "manualReceive": True,
        })
        data = r.get("data") or {}
        sale = data.get("activitySales") or {}
        return str(sale.get("salesUnitName") or ""), str(data.get("lotteryRecord") or ""), r

    def receive(self, record):
        return self.post("/lottery/receivePrize", {
            "activityType": 3, "channelNo": self.channel, "referer": self.referer,
            "serialNumbers": [record], "wtAc": self.wtac, "wtAcId": str(uuid.uuid4()),
        })


def draw_all(shop, steps, limit=5, dwell=1.5):
    """把剩余次数抽完并领奖，返回中奖名列表。"""
    wins = []
    for i in range(limit):
        if shop.remain() <= 0:
            break
        try:
            name, record, r = shop.lottery()
        except cmcc.AuthError:
            raise
        except cmcc.ApiError as exc:
            steps.append("第 %d 抽异常: %s" % (i + 1, exc))
            break
        if not name or name == "未中奖":
            steps.append("第 %d 抽未中奖（%s）" % (i + 1, r.get("msg") or r.get("code")))
            time.sleep(dwell)
            continue
        steps.append("第 %d 抽中: %s" % (i + 1, name))
        wins.append(name)
        if record:
            try:
                rr = shop.receive(record)
                steps.append("  领奖%s" % ("成功" if ok(rr) else "失败(%s)" % (rr.get("msg") or rr.get("code"))))
            except cmcc.AuthError:
                raise
            except cmcc.ApiError as exc:
                steps.append("  领奖异常: %s" % exc)
        time.sleep(dwell)
    return wins
