"""任务注册表。

每个任务模块只需提供：
  ID / TITLE / ORDER
  status(client) -> {"metrics": [{k,v,cls}], "note": str, "done_today": bool}
  run(client)    -> {"ok": bool, "msg": str, "steps": [str], "metrics": [...]}
在 __init__.py 的 ALL 里加一行，app.py / 面板会自动多一张卡片。
"""
from . import qwhd_mark, wedrecharge, aimfamily, zhouzhou, qiri, rrllh, huashi, xyzz, wljxmh

ALL = [qwhd_mark, wedrecharge, aimfamily, zhouzhou, qiri, rrllh, huashi, xyzz, wljxmh]
