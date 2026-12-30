"""Official cloud survey protocol; answers must come from the account owner.

Source: QnrTomatoOrange.063f54dbee3ff594c952.js. The questionnaire is queried
fresh before each attempt. Neither default ratings nor callback completions
are generated here, and the survey session never receives a cloud JWT.
"""

import copy
import json

from curl_cffi import requests

from .activities import ActivityError, ActivityNetworkError
from .execution import NetworkFailure, request

BASE = "https://eva.customer.10086.cn"
QUESTIONNAIRE_ID = "2021102215352902101051001"
QUESTION_IDS = (
    "2021102215280514501055001", "2021102215310724201055001",
    "2021102215322152001055001", "2021102215335990501055001",
)
ENTRY = BASE + "/dysurvey/QnrTomatoOrange.html?questionnaireId=" + QUESTIONNAIRE_ID + "&sertype=93&channelid=1109"
QUERY = "/dysurveynamicQnr/queryCssQnrById"
SUBMIT = "/dysurveyH5Response/dynamicQuestion"


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _text(value, label):
    if not isinstance(value, str) or any(ord(char) < 32 and char not in "\n\t" for char in value):
        raise ActivityError(label + "格式不正确")
    # The official form counts Chinese/full-width characters as two.
    if sum(1 if 1 <= ord(char) <= 126 or 65376 <= ord(char) <= 65439 else 2 for char in value) > 500:
        raise ActivityError(label + "超过官方500字符限制")
    return value


def _questionnaire(value):
    rows = value.get("questionList") if isinstance(value, dict) else None
    if (not isinstance(value, dict) or value.get("qnrId") != QUESTIONNAIRE_ID
            or not isinstance(rows, list) or len(rows) != 4
            or any(not isinstance(row, dict) for row in rows)
            or [row.get("questionId") for row in rows] != list(QUESTION_IDS)
            or [row.get("questionType") for row in rows] != ["S", "T", "A", "T"]
            or [rows[index].get("required") for index in (0, 1, 3)] != ["Y", "Y", "Y"]
            or rows[2].get("required") not in ("N", "Y")
            or any(row.get("effective") != "1" or not isinstance(row.get("questionName"), str)
                   or not row["questionName"].strip() or type(row.get("questionNum")) is not int
                   or row["questionNum"] != index for index, row in enumerate(rows, 1))
            or type(rows[0].get("intervalMin")) is not int or rows[0]["intervalMin"] != 1
            or type(rows[0].get("intervalMax")) is not int or rows[0]["intervalMax"] != 10
            or rows[3].get("tagList") != ["是", "否"]):
        raise ActivityError("云盘问卷题目或选项已变化，请重新核对真实答案，未提交")
    bands = rows[0].get("questionItemList")
    if (not isinstance(bands, list) or len(bands) != 3
            or any(not isinstance(band, dict) for band in bands)
            or [(band.get("minScore"), band.get("maxScore")) for band in bands] != [(1, 6), (7, 8), (9, 10)]
            or any(band.get("tagEntityList") != [] for band in bands)
            or bands[1].get("tagQuestRelaList") != [] or bands[2].get("tagQuestRelaList") != []
            or not isinstance(bands[0].get("tagQuestRelaList"), list)
            or len(bands[0]["tagQuestRelaList"]) != 1
            or not isinstance(bands[0]["tagQuestRelaList"][0], dict)
            or bands[0]["tagQuestRelaList"][0].get("relaQuestionId") != QUESTION_IDS[1]
            or bands[0]["tagQuestRelaList"][0].get("tagRelaType") != "Y"
            or rows[1].get("tagRela") != "1"):
        raise ActivityError("云盘问卷评分联动已变化，请重新核对真实答案，未提交")
    for row in (rows[1], rows[3]):
        tags, labels = row.get("tagEntityList"), row.get("tagList")
        if (not isinstance(tags, list) or not isinstance(labels, list)
                or any(not isinstance(tag, dict) for tag in tags)
                or [tag.get("tagName") for tag in tags] != labels):
            raise ActivityError("云盘问卷选项已变化，请重新核对真实答案，未提交")
    return value


def _form_state(questionnaire, score, improvements, other, suggestion, follow_up):
    """Mirror the official Vue form's normalized and selected question state.

    evaluateResult is the displayed dataTable, including interval/label flags.
    A high rating removes the conditional improvement question from that table.
    These are the user's answers, never a task-completion callback.
    """
    result = copy.deepcopy(questionnaire)
    rows = []
    for index, row in enumerate(result["questionList"]):
        if index == 1 and score > 6:
            continue
        row.update(requiredCopy=row["required"], intervalList=[], questionMsg="", qsItemList="",
                   score="", indexReplace=-1, LabelList=[], st_flag=False, suggestion="",
                   checkbox=False, required_flag=False)
        tags = row.get("tagEntityList") or []
        items = row.get("questionItemList") or []
        if tags and not items:
            selected = improvements if index == 1 else ["是" if follow_up else "否"]
            for position, tag in enumerate(tags):
                tag["questionItemId"] = str(position)
                tag["flag"] = tag.get("tagName") in selected
                if tag["flag"] and tag.get("tagName") == "其他":
                    tag["suggestion"] = other
            row["LabelList"] = [{"questionTitle": row["questionName"], "questionId": row["questionId"],
                                 "questionItemId": "", "text": "", "flag": False, "msg": "",
                                 "qsItemList": tags, "textHint": row.get("textHint", ""),
                                 "exclusionRules": "", "tagCnt": row.get("tagCnt")}]
            row["required_flag"] = bool(selected)
        if items and not tags:
            for grade in range(row["intervalMin"], row["intervalMax"] + 1):
                source = next((item for item in items
                               if item["minScore"] <= grade <= item["maxScore"]), {})
                interval = {"questionTitle": row["questionName"], "questionId": row["questionId"],
                            "questionItemId": grade, "text": grade, "flag": grade <= score,
                            "msg": source.get("scoreHint", ""),
                            "qsItemList": source.get("tagEntityList", ""),
                            "tagQuestRelaList": source.get("tagQuestRelaList", [])}
                row["intervalList"].append(interval)
                if grade == score:
                    row.update(questionMsg=interval["msg"], qsItemList=interval["qsItemList"],
                               score=score, indexReplace=grade - row["intervalMin"],
                               required_flag=True, st_flag=grade != row["intervalMin"])
        if index == 2:
            row.update(suggestion=suggestion, required_flag=bool(suggestion.strip()))
        rows.append(row)
    result.update(questionList=rows, dictCode=False, messageFlag=False, image="", suggestion="")
    return result


class CloudSurveyClient:
    def __init__(self, *, progress=lambda message: None, session=None):
        self.progress = progress
        self.session = session or requests.Session(impersonate="chrome120", trust_env=False)
        self.session.cookies.clear()
        self.headers = {"Accept": "application/json, text/javascript, */*; q=0.01",
                        "Referer": ENTRY, "Origin": BASE, "X-Requested-With": "XMLHttpRequest"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.session.cookies.clear()
        self.session.close()

    def _post(self, path, payload, *, read_only):
        try:
            response = request(self.session, "POST", BASE + path, data=payload, headers=self.headers,
                               timeout=20, allow_redirects=False,
                               stage="读取云盘官方问卷" if read_only else "提交用户明确填写的云盘问卷",
                               emit=self.progress, read_only=read_only, business_write=not read_only)
        except NetworkFailure as error:
            raise ActivityNetworkError(error) from None
        if response.status_code != 200:
            raise ActivityError("云盘问卷 HTTP %s，未重复提交" % response.status_code)
        return response

    def questions(self):
        response = self._post(QUERY, {"questionnaireId": QUESTIONNAIRE_ID}, read_only=True)
        try:
            result = response.json()
        except (ValueError, TypeError):
            raise ActivityError("云盘问卷返回非 JSON，未提交") from None
        if (not isinstance(result, dict) or type(result.get("status")) is not int
                or result["status"] != 0 or result.get("success") is not True
                or not isinstance(result.get("data"), dict)):
            raise ActivityError("云盘问卷题目查询未确认，未提交")
        return _questionnaire(result["data"])

    @staticmethod
    def prepare(questionnaire, answers):
        _questionnaire(questionnaire)
        if not isinstance(answers, dict):
            raise ActivityError("调查问卷需要用户真实评分和是否接受回访的答案")
        score, follow_up = answers.get("score"), answers.get("follow_up")
        if type(score) is not int or not 1 <= score <= 10 or type(follow_up) is not bool:
            raise ActivityError("调查问卷必须明确提供1–10分评分及是否接受回访，未代填")
        improvements = answers.get("improvements", [])
        if (not isinstance(improvements, list) or any(not isinstance(item, str) for item in improvements)
                or len(improvements) != len(set(improvements))):
            raise ActivityError("问卷改进选项格式不正确")
        rows = copy.deepcopy(questionnaire["questionList"])
        allowed = rows[1].get("tagList")
        if not isinstance(allowed, list) or any(item not in allowed for item in improvements):
            raise ActivityError("问卷改进选项与官方题目不匹配")
        if score <= 6 and not improvements:
            raise ActivityError("评分1–6分时，需用户真实选择需要改进的方面，未代填")
        if score > 6 and improvements:
            raise ActivityError("当前评分不显示改进题，未提交隐藏题答案")
        other = _text(answers.get("other", ""), "其他改进意见")
        if "其他" in improvements and not other.strip():
            raise ActivityError("选择其他改进项时，需用户明确填写意见")
        if other and "其他" not in improvements:
            raise ActivityError("其他改进意见缺少对应的官方选项")
        suggestion = _text(answers.get("suggestion", ""), "问卷建议")
        if rows[2]["required"] == "Y" and not suggestion.strip():
            suggestion = _text(answers.get("required_suggestion", ""), "必填问卷建议")
            if not suggestion.strip():
                raise ActivityError("当前问卷意见已变为必填，需要用户明确填写，未代填")
        question_list = []
        for index, row in enumerate(rows):
            labels, selected_score, selected_text = [], "", ""
            if index == 0:
                selected_score = score
            elif index == 1:
                if score > 6:
                    continue
                labels = [{"surveyLable": item, "surLaSuggestion": other if item == "其他" else ""}
                          for item in improvements]
            elif index == 2:
                if not suggestion.strip():
                    continue
                selected_text = suggestion
            else:
                labels = [{"surveyLable": "是" if follow_up else "否", "surLaSuggestion": ""}]
            question_list.append({"score": selected_score, "questionId": row["questionId"],
                                  "questionTitle": row["questionName"], "answerOrder": row["questionNum"],
                                  "surveyObjType": row.get("surveyObjType") or "",
                                  "suggestion": selected_text, "surveyLables": labels})
        return {"answers": {"qnrSuggestion": "", "questionList": question_list},
                "questionnaire": _form_state(questionnaire, score, improvements, other,
                                              suggestion, follow_up)}

    def submit(self, submission, encrypted_phone):
        if not isinstance(encrypted_phone, str) or not encrypted_phone.strip():
            raise ActivityError("云盘问卷缺少官方加密号码，未提交")
        questionnaire = submission["questionnaire"]
        payload = {"questionList": _json(submission["answers"]), "token": "", "serNum": encrypted_phone,
                   "channelId": "1109", "serType": "93", "prvo": "", "qnrId": QUESTIONNAIRE_ID,
                   "h5PageUrlWeb": "", "servalue": "", "evaluateResult": _json(questionnaire),
                   "detailsUrl": "/dysurvey/detailsofTomatoOrange.html?taskSheetId=",
                   "mobileNumber": "", "SurveyReqID": "", "client": "", "timestamp": ""}
        response = self._post(SUBMIT, payload, read_only=False)
        if response.text.strip() not in ("1", "2"):
            raise ActivityError("云盘问卷未返回成功或已提交结果，未重复提交")
        self.progress("[确认] 官方问卷已接受用户答案；继续核对云盘任务认可和到账")
