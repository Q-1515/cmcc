"""Protocol gaps confirmed by auditing the bundled app and current public clients."""

from .activities import ActivityError

UNAVAILABLE = {
    "rank_lexiaoxiao": "冲榜乐消消：当前游戏入口与赛季接口尚未核实，不能提交模拟成绩或预设领取请求",
}


def require_verified_protocol(task_id):
    raise ActivityError("尚未接入：" + UNAVAILABLE[task_id])
