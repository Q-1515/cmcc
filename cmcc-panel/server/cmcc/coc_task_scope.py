"""Free canvas task shapes supported by the official task/visit API."""

import re
from urllib.parse import urlsplit

BROWSE_TASK_IDS = frozenset((3097, 3098, 3099, 3108, 3243, 3244, 3245, 3246, 3247))
CANVAS = "/coc3/canvas/rightsmarket-h5-canvas/online/"


def can_browse(task):
    if (not isinstance(task, dict) or type(task.get("taskId")) is not int
            or task["taskId"] not in BROWSE_TASK_IDS or type(task.get("taskType")) is not int
            or task["taskType"] != 1 or type(task.get("unfinishRedirectType")) is not int
            or task["unfinishRedirectType"] != 1 or type(task.get("isVipPass")) not in (bool, int)
            or task.get("isVipPass") not in (True, 1)):
        return False
    title, button, url = (task.get("taskMainTitle"), task.get("unfinishButtonText"),
                          task.get("unfinishRedirectUrl"))
    if (not isinstance(title, str) or not title.strip() or len(title) > 100
            or not isinstance(button, str) or button not in ("去浏览", "去看看")
            or not isinstance(url, str) or any(c in title + url for c in "\r\n")):
        return False
    try:
        target = urlsplit(url)
        return (target.scheme == "https" and target.hostname == "dev.coc.10086.cn"
                and target.port in (None, 443) and not target.username and not target.password
                and bool(re.fullmatch(re.escape(CANVAS) + r"[A-Za-z0-9_-]+", target.path)))
    except ValueError:
        return False
