# -*- coding: utf-8 -*-
"""
答案处理
========

平台答案接口返回的是一段 AES 密文，解密后是**数组 JSON**，每个元素对应一道小题：

.. code-block:: json

    [{
      "id": 1234567890123456789,
      "quesId": "...",
      "content": "<p>题干 HTML</p>",
      "answer": "{\\"children\\":[{\\"answers\\":[\\"B\\"]}]}",
      "analysis": "{\\"children\\":[{\\"analysis\\":\\"解析\\"}]}"
    }]

注意 ``answer`` / ``analysis`` 本身又是**字符串形式的 JSON**（双重编码），这是
U校园的祖传设计。不同题型取答案的位置也不同，见 :func:`extract_answers`。

平台没给答案时，可选地用 LLM 兜底（OpenAI 兼容接口），prompt 与解析规则沿用
反编译源码里的实现。
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Dict, List, Optional

import requests

from .course import BaseType
from .logbus import BUS
from .submit import plain_text

#: 需要从 answer.children[].answers 取值的题型
_FROM_ANSWERS = (
    BaseType.MATERIAL_BANKED_CLOZE,
    BaseType.SINGLE_CHOICE,
    BaseType.SEQUENCE,
    BaseType.BASIC_SCOOP_CONTENT,
    BaseType.TRANSLATION,
    BaseType.VIDEO_POPUP,
)

#: 需要从 analysis.children[].analysis 取值的题型
_FROM_ANALYSIS_CHILDREN = (BaseType.SHORT_ANSWER,)

#: 纯学习型，本来就没有答案
_NO_ANSWER = (
    BaseType.RICH_TEXT_READ,
    BaseType.TEXT_LEARN,
    BaseType.VIDEO_POINT_READ,
    BaseType.VOCABULARY,
    BaseType.INPUT,
)


def _loads(text: Any) -> Any:
    if isinstance(text, (dict, list)):
        return text
    if not text:
        return None
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def parse_answer_payload(decrypted: str) -> List[Dict[str, Any]]:
    """把解密后的字符串解析成题目列表。"""
    data = _loads(decrypted)
    if not isinstance(data, list):
        raise ValueError("答案不是数组 JSON")
    return [item for item in data if isinstance(item, dict)]


def question_content(item: Dict[str, Any]) -> str:
    """题干纯文本（喂给 LLM 用）。"""
    return plain_text(str(item.get("content") or ""))


def question_options(item: Dict[str, Any]) -> str:
    """尽力从题干里抠出选项行（A. xxx / B、xxx）。"""
    text = question_content(item)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    options = [line for line in lines if re.match(r"^[A-Za-z][\.、\)）]", line)]
    return "\n".join(options)


def extract_answers(decrypted: str, index: int, question_type: str) -> List[str]:
    """按题型从答案 JSON 里取出该小题的答案列表（取不到返回空列表）。"""
    items = parse_answer_payload(decrypted)
    if index >= len(items):
        return []
    item = items[index]

    if question_type in _NO_ANSWER:
        return []

    if question_type in _FROM_ANALYSIS_CHILDREN:
        analysis = _loads(item.get("analysis"))
        if isinstance(analysis, dict):
            values = [str(child.get("analysis") or "").strip()
                      for child in (analysis.get("children") or []) if isinstance(child, dict)]
            values = [v for v in values if v]
            if values:
                return values
        single = str((analysis or {}).get("analysis") or "").strip()
        return [single] if single else []

    if question_type == BaseType.WRITING:
        analysis = _loads(item.get("analysis"))
        if isinstance(analysis, dict):
            text = str(analysis.get("analysis") or "").strip()
            if text:
                return [text]
        return []

    if question_type in _FROM_ANSWERS:
        answer = _loads(item.get("answer"))
        if isinstance(answer, dict):
            values: List[str] = []
            for child in answer.get("children") or []:
                if not isinstance(child, dict):
                    continue
                raw = child.get("answers")
                if isinstance(raw, list) and raw:
                    values.append(str(raw[0]))
            return values
        return []

    # 未知题型：交给上层决定（通常跳过）
    return []


def answer_instance_id(decrypted: str, index: int) -> int:
    """取该小题的 instanceId（提交时要用）。"""
    items = parse_answer_payload(decrypted)
    if index >= len(items):
        return 0
    try:
        return int(items[index].get("id") or 0)
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- #
# LLM 兜底
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """你是大学英语课程的答题助手。根据题目和题型给出答案。
严格按 JSON 输出：{"Answer": ["答案1", "答案2"]}
- 单选题：只输出一个选项的原文（逐字复制选项文本，不要只给字母）
- 多选题：输出多个选项原文
- 填空题：按空位顺序输出多个答案；只有一个空就输出一个
- 判断题：只输出 "正确" 或 "错误"
- 简答/写作/翻译：输出一段通顺的答案文本
只输出 JSON，不要解释，不要 Markdown。"""


class LLMAnswerer:
    """OpenAI 兼容接口答题器（DeepSeek / 通义 / 任意兼容网关都行）。"""

    def __init__(
        self,
        endpoint: str,
        api_key: str,
        model: str = "deepseek-chat",
        temperature: float = 0.0,
        timeout: float = 60.0,
        min_interval: float = 3.0,
        proxy: str = "",
    ) -> None:
        self.endpoint = (endpoint or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.min_interval = max(0.0, min_interval)
        self.proxy = proxy
        self._last_call = 0.0
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.endpoint and self.api_key)

    def answer(self, content: str, question_type: str, options: str = "") -> List[str]:
        """返回答案列表；任何异常都返回空列表（不阻塞刷课）。"""
        if not self.enabled or not content.strip():
            return []
        with self._lock:
            gap = time.monotonic() - self._last_call
            if self._last_call and gap < self.min_interval:
                time.sleep(self.min_interval - gap)
            self._last_call = time.monotonic()

        user = f"题型：{question_type or '未知'}\n题目：{content}"
        if options.strip():
            user += f"\n选项：\n{options}"
        body = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user},
            ],
        }
        proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        try:
            response = requests.post(
                f"{self.endpoint}/chat/completions",
                json=body,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self.timeout,
                proxies=proxies,
            )
        except requests.RequestException as exc:
            BUS.warn(f"LLM 请求异常：{exc.__class__.__name__}")
            return []
        if response.status_code >= 400:
            BUS.warn(f"LLM 请求失败：HTTP {response.status_code} {response.text[:120]}")
            return []
        answers = parse_llm_response(response.text)
        if answers:
            BUS.info(f"LLM 兜底答案：{answers}")
        else:
            BUS.warn(f"LLM 返回无法解析：{response.text[:120]}")
        return answers


def parse_llm_response(body: str) -> List[str]:
    """从 chat/completions 响应里取答案。"""
    try:
        root = json.loads(body)
        choices = root.get("choices") or []
        if not choices:
            return []
        message = choices[0].get("message") or {}
        content = message.get("content") or message.get("reasoning_content") or ""
        return extract_llm_answers(content)
    except (ValueError, TypeError, AttributeError):
        return []


def extract_llm_answers(content: str) -> List[str]:
    """容错地从模型输出里抠出 {"Answer": [...]}。"""
    if not content:
        return []
    text = content.strip()
    start, end = text.find("{"), text.rfind("}")
    candidate = text[start:end + 1] if 0 <= start < end else text
    obj = _loads(candidate)
    if not isinstance(obj, dict):
        return []
    value = obj.get("Answer") or obj.get("answer")
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    parts = re.split(r"[\n;；]", str(value))
    return [p.strip() for p in parts if p.strip()]