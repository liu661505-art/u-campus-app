# -*- coding: utf-8 -*-
"""
提交请求体构造
==============

U校园的交卷接口 ``/course/api/v3/newExploration/submit`` 对 body 结构很敏感，
字段少一个就 400、多一个字段又可能被判异常。这里逐个字段照抄反编译源码
（``WebUtils.createSubmitBody``），只做两处改进：

* HTML 转纯文本用标准库 ``html.unescape`` + 正则去标签，不引 jsoup；
* 非法字符过滤只保留"平台允许"的字符集，避免答案里带 emoji 被拒。

两种 body：

* **preset**：纯学习型任务（视频/阅读/词汇），``quesDatas`` 为空、``submitType=2``；
* **answer**：需要真实答案的题，带 ``quesDatas`` 与 ``thirdPartyJudges``。
"""

from __future__ import annotations

import html
import json
import re
import time
from typing import Any, Dict, List

from .course import BaseType

#: 平台允许的字符（其余替换成空格）；与源码的字符集对齐，只是写得更易读
_ILLEGAL = re.compile(
    r"[^\w\s\u0080-\u024F\u0400-\u04FF\u2000-\u206F\u3000-\u303F"
    r"\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7AF\uFF00-\uFFEF"
    r"“”‘’—–…·、。，；：？！（）《》【】「」『』]",
    re.UNICODE,
)
_TAG = re.compile(r"<[^>]+>")


def plain_text(raw: str) -> str:
    """把富文本题干/答案转成纯文本。"""
    if not raw:
        return ""
    text = html.unescape(_TAG.sub(" ", str(raw)))
    text = text.replace("\u00a0", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def clean_answer(raw: str) -> str:
    """答案后处理：去标签 → 过滤非法字符 → 压空白。"""
    text = plain_text(raw)
    text = _ILLEGAL.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _judge(value: str, question_type: str) -> Dict[str, Any]:
    payload = [{"recordDetail": {"score": 100.00, "comment": ""}}]
    return {
        "value": value,
        "question_type": question_type,
        "reply_type": "objective",
        "payloads": payload,
    }


def build_preset_body(group_id: str, course_id: str, open_id: str) -> Dict[str, Any]:
    """纯学习型任务的提交体（不答题，只上报"学完了"）。"""
    return {
        "quesDatas": [],
        "groupId": group_id,
        "isCompleted": [],
        "thirdPartyJudges": "[]",
        "submitType": 2,
        "hideLoading": True,
        "associationGroupId": "",
        "courseId": course_id,
        "openId": open_id,
        "version": "default",
    }


def build_answer_body(
    instance_id: int,
    answers: List[str],
    group_id: str,
    course_id: str,
    open_id: str,
    question_type: str = BaseType.SINGLE_CHOICE,
) -> Dict[str, Any]:
    """单题作答的提交体。"""
    children = []
    judges = []
    is_completed = []
    for raw in answers:
        value = clean_answer(raw)
        children.append({"value": [value], "isDone": True})
        judges.append(_judge(value, "basic"))
        is_completed.append(True)

    answer_obj = {
        "value": [],
        "children": children,
        "progress": {},
        "record": {"url": ""},
    }
    ques_data = {
        "instanceId": str(instance_id),
        "answer": json.dumps(answer_obj, ensure_ascii=False, separators=(",", ":")),
        "context": json.dumps({"state": "submitted"}, separators=(",", ":")),
        "contextVersion": 0,
        "answerVersion": 0,
    }
    submit_type = 2 if question_type in BaseType.STUDY_MODES else 1
    return {
        "quesDatas": [ques_data],
        "groupId": group_id,
        "isCompleted": is_completed,
        "thirdPartyJudges": json.dumps(judges, ensure_ascii=False, separators=(",", ":")),
        "submitType": submit_type,
        "hideLoading": False,
        "associationGroupId": "",
        "courseId": course_id,
        "openId": open_id,
        "version": "default",
    }


def build_multi_body(
    instance_ids: List[int],
    answers: List[List[str]],
    group_id: str,
    course_id: str,
    open_id: str,
    question_types: List[str],
) -> Dict[str, Any]:
    """多小题任务的提交体（一个任务里套多道题的情况）。

    结构比单题复杂：每题都要带 ``courseAnswer`` / ``courseAnswerMap`` / 满分
    ``submitInfo``。字段完全照搬源码 ``WebUtils.createSubmitBody`` 的多题分支。
    """
    if not (len(instance_ids) == len(answers) == len(question_types)):
        raise ValueError("instance_ids / answers / question_types 长度必须一致")
    session_now_ms = int(time.time() * 1000)
    session_now_s = session_now_ms // 1000
    total_blanks = sum(len(a) for a in answers)

    def course_answer_block(ques_id: str, blanks: int, submit_info: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "isStudy": False,
            "groupId": group_id,
            "quesId": ques_id,
            "isRight": [True] * blanks,
            "isDone": [True] * blanks,
            "subPct": [1] * blanks,
            "counted": [True] * blanks,
            "isObjective": [True] * blanks,
            "firstSubmit": False,
            "submitInfo": submit_info,
        }

    submit_info = {
        "group_id": group_id,
        "strategyId": 0,
        "record_grade": {"scorePct": 1.0, "ts": session_now_ms},
        "state": {
            "expired": False,
            "lastSubmit": session_now_s,
            "not_start": False,
            "real_score_pct": "1.0",
            "score": [1] * total_blanks,
            "score_avg": "100",
            "score_pct": "1.0",
            "state": 0,
        },
        "strategy": {
            "endTime": session_now_s + 30 * 24 * 3600,
            "record_every_submit": False,
            "record_max_submit": False,
            "required": True,
            "startTime": session_now_s,
            "task_mini_score_pct": 0,
        },
        "version": str(session_now_s),
        "pass": True,
    }

    shared_map = {
        str(qid): course_answer_block(str(qid), len(answers[i]), submit_info)
        for i, qid in enumerate(instance_ids)
    }

    ques_datas = []
    is_completed: List[bool] = []
    judges: List[Dict[str, Any]] = []
    for i, qid in enumerate(instance_ids):
        qid_str = str(qid)
        cleaned = [clean_answer(a) for a in answers[i]]
        children = [{"value": [v], "isDone": True, "isRight": True, "replyCategory": "objective"}
                    for v in cleaned]
        answer_obj = {"value": [], "children": children, "progress": {}, "record": {"url": ""}}
        for value in cleaned:
            is_completed.append(True)
            judges.append({
                "value": value,
                "question_type": _judge_type(question_types[i]),
                "reply_type": _reply_type(question_types[i]),
                "versions": {"course": 0, "group": 1, "template": 1, "answer": 0, "content": 0},
                "payloads": [],
            })
        ques_datas.append({
            "courseAnswer": course_answer_block(qid_str, len(cleaned), submit_info),
            "courseAnswerMap": shared_map,
            "instanceId": qid_str,
            "answer": json.dumps(answer_obj, ensure_ascii=False, separators=(",", ":")),
            "context": json.dumps({"state": "submitted"}, separators=(",", ":")),
            "contextVersion": 1,
            "answerVersion": 0,
        })

    submit_type = 2 if all(t in BaseType.STUDY_MODES for t in question_types) else 1
    return {
        "quesDatas": ques_datas,
        "groupId": group_id,
        "isCompleted": is_completed,
        "thirdPartyJudges": json.dumps(judges, ensure_ascii=False, separators=(",", ":")),
        "submitType": submit_type,
        "hideLoading": False,
        "associationGroupId": "",
        "courseId": course_id,
        "openId": open_id,
        "version": "default",
    }


def _judge_type(question_type: str) -> str:
    if "banked" in question_type or "cloze" in question_type:
        return "material-banked-cloze"
    return question_type.replace("_", "-")


def _reply_type(question_type: str) -> str:
    if "banked" in question_type or "cloze" in question_type:
        return "bankedcloze"
    return "objective"