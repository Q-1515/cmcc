# !/usr/bin/env python3
# -*- coding: utf-8 -*-

"""郑州移动微信签到（需环境变量 yd66_query，未配置时安静跳过）。"""

import os
import sys

import requests

yd66_query = os.environ.get("yd66_query")
if not yd66_query:
    print("[[SUMMARY]] 跳过：郑州移动签到需配置 yd66_query（微信抓包查询串）")
    sys.exit(0)

url = "https://zxkwx-boot.hacitd.com/wx-act/signAct/signActApi/signInNow/?" + yd66_query
headers = {
    "Accept": "*/*",
    "X-Requested-With": "XMLHttpRequest",
    "Accept-Encoding": "gzip, deflate, br",
    "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    "Connection": "keep-alive",
}

try:
    res = requests.get(url, headers=headers, timeout=20).json()
except Exception as exc:
    print("[[SUMMARY]] 郑州移动签到网络异常：%s" % type(exc).__name__)
    sys.exit(1)
print(res)
