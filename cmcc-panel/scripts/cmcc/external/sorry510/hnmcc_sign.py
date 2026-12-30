# !/usr/bin/env python3
# -*- coding: utf-8 -*-

"""河南移动签到（需环境变量 hnmcc_cookie，未配置时安静跳过）。"""

import os
import sys

import requests

hnmcc_cookie = os.environ.get("hnmcc_cookie")
if not hnmcc_cookie:
    print("[[SUMMARY]] 跳过：河南移动签到需配置 hnmcc_cookie（河南移动 H5 抓包 Cookie）")
    sys.exit(0)

url = "https://h5.ha.chinamobile.com/hnmccClientWap/signNewEdition/signDraw4h.do?r=0.07179090996369186"
headers = {
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Cookie": hnmcc_cookie,
}
data = {"channel": "channel_WDTB", "taskId": "", "from": "", "group": False}

try:
    res = requests.post(url, headers=headers, data=data, timeout=20).json()
except Exception as exc:
    print("[[SUMMARY]] 河南移动签到网络异常：%s" % type(exc).__name__)
    sys.exit(1)
print(res)
