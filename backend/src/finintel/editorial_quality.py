"""只检查直播生成文案。返回定位与原因，不改写原文或把正文附到提醒中。"""

import re
from collections import deque
from collections.abc import Sequence

# report 单节上限 20000 字。超长旧数据只查前缀中的完整句，避免截断否定或因果。
_FIELD_LIMIT = 32_768
_REASONS = ("window", "speaker", "checklist", "repeat")
_EXCERPT = re.compile(r"(?:^|[;；｜·])\s*(?:逐字稿(?:摘录|原文)|原文摘录)")
_QUOTES = {"“": "”", "「": "」", "『": "』", "‘": "’", "《": "》", '"': '"', "'": "'"}
_QUOTED = "\ufffc"
_SENTENCE = re.compile(r"[^。！？!?\r\n]+[。！？!?]?")

# “窗口”可指交易时段或业务窗口。完整词须有明确的文本处理语境。
_WINDOW = re.compile(
    r"(?:本|全|整|当前|这一?|[上前]一|(?<![车关合锁装])[上前])个?窗(?!口|户|帘|台|外|边|框|子|玻璃)"
    r"|(?:本|全|整|当前|这一?|[上前]一?)个?窗口(?=(?:内|中)?(?:主播|博主|仅新增|主要(?:讲|围绕|讨论)"
    r"|已?(?:谈到|提到|提及|出现内容)|所述|重申|未(?:说明|给出|新增)|为(?:博主|主播)))"
    r"|(?:^|[，；：])窗口(?=(?:内|中)?(?:博主|主播|谈到|提到|重申|仅新增|主要(?:讲|讨论))"
    r"|延续[^，；：]{0,60}重申|为[^，；：]{0,40}互动"
    r"|[前后]半[^。]{0,48}(?:闲聊|寒暄|互动|读稿))"
)
_SPEAKER = re.compile(
    r"(?:^|[\s，,：:；;｜、]|本场|本次|随后|提到|表示|认为|据|按|问|请|喷|仅新增|延续|"
    r"直播中|(?:网友|观众|读者|粉丝)感谢|(?<!不)是(?=主播对)|^窗口[内中]?|"
    r"(?:本|全|整|当前)窗口?(?:内|中|为)?)主播"
    r"(?!们|行业|职业|岗位|培训|招聘|带货|群体|从业|资格|收入|薪资|这个职业|的(?:工作|职业|收入|岗位))"
)
_MISSING = re.compile(r"(?:也|且|但)?(?:未(?:给出?|提供|新增|提及|指明|说明|涉及)|无)(.+)")
_FIELD = re.compile(
    r"(?:具体|任何|明确的?|新的?)?(?:可核验的?)?(?:证券(?:代码|标的|名称)?|书名|文件|数量|数字"
    r"|(?:财经)?数据(?:口径)?"
    r"|(?:原文|消息|数据)?来源|口径|单位|标的|时段|幅度|消息原文|对象|生效安排|时间口径|发布(?:方|时间)"
    r"|引文|币种|指数|个股|财经细节|细节|观点|预测|政策)"
)
_COMMENT = re.compile(
    r"属(?:于)?(?:对)?前述(?:财经)?(?:读稿|闲聊|互动)?话题的延续(?:性强调|与口头互动)?"
    r"|未展开实质内容|无实质财经内容|不构成主题性判断"
)
_EMPTY = re.compile(r"(?:无实质(?:财经)?(?:信息|内容)|未涉及(?:具体|实质)?财经内容)")
_SHORT_LIST = re.compile(
    r"(?:(?:具体)?证券或财经数据|具体数据口径或可核验的?引文|可核验的?口径或具体标的)"
)
_CONDITION = re.compile(
    r"如果|假设|假如|若|只要|只有|除非|一旦|否则|前提|条件|限制|风险|不得|不能|不应|不宜|"
    r"不代表|不构成(?!主题性判断)|并非|尚未|未必|不确定|不保证|仅供|提示投资者"
)
_DISCLOSURE = re.compile(r"公告|披露|研报|招股书|财报|质疑|理由|原因|依据|核实|采信|警示|监管要求")
_SUBJECT = re.compile(r"公司|企业|发行人|证据")


def _visible(text: str) -> str:
    """线性扫描引语，同形嵌套按深度匹配，未闭合时保护至末尾。"""
    if len(text) > _FIELD_LIMIT:
        end = max(text.rfind(ch, 0, _FIELD_LIMIT) for ch in "。！？!?\r\n")
        text = text[: end + 1]
    pieces: list[str] = []
    start = depth = 0
    opening = closing = ""
    for i, char in enumerate(text):
        if depth:
            if char == closing:
                depth -= 1
                if not depth:
                    start = i + 1
            elif char == opening:
                depth += 1
        elif char in _QUOTES:
            pieces.extend((text[start:i], _QUOTED))
            opening, closing, depth = char, _QUOTES[char], 1
    if not depth:
        pieces.append(text[start:])
    return "".join(pieces).strip()


def _checklist(sentence: str) -> bool:
    """只认句尾的固定字段枚举。冒号引述、后续判断和披露限制都可能是证据。"""
    if _CONDITION.search(sentence) or _DISCLOSURE.search(sentence) or _SUBJECT.search(sentence):
        return False
    parts = re.split(r"([，,；;：:])", sentence)
    found = False
    for i in range(len(parts) - 1, -1, -2):
        clause = parts[i].strip()
        frame = _WINDOW.match(clause)
        if frame:
            clause = clause[frame.end() :].lstrip()
        if _EMPTY.fullmatch(clause):
            if i and parts[i - 1] in (":", "："):
                return False
            found = True
            continue
        if _COMMENT.fullmatch(clause):
            continue
        match = _MISSING.fullmatch(clause)
        if not match:
            break
        if i and parts[i - 1] in (":", "："):
            return False
        fields = match[1]
        if clause.startswith("但") and not fields.startswith(("消息来源", "消息原文", "原文来源")):
            return False
        if frame:
            fields = re.sub(r"^[\u3400-\u9fff]{2,8}的(?=具体)", "", fields)
        items = re.split(r"[、或及与和]", fields)
        if not all(_FIELD.fullmatch(item.strip()) for item in items):
            break
        found |= len(items) >= (2 if frame else 3) or bool(_SHORT_LIST.fullmatch(fields))
    return found


def _comparable(text: str, minimum: int) -> str:
    if _QUOTED in text or _CONDITION.search(text) or _DISCLOSURE.search(text):
        return ""
    if re.search(r"[！!?？未不]|没有|并无|否认|切勿|禁止", text):
        return ""
    normalized = "".join(text.split()).rstrip("。")
    first, _, _ = normalized.partition("。")
    if len(first) < minimum and all(s == first for s in normalized.split("。")):
        return ""
    return normalized if sum(c.isalnum() for c in normalized) >= minimum else ""


def inspect_copy(blocks: Sequence[tuple[str, str]]) -> list[tuple[int, str]]:
    """按块、原因稳定返回，每块每原因最多一次。仅在后一次出现时提示重复。

    每个字段只做常数次线性扫描。哈希集合平均耗时 O(块数 + 检查字数)，
    除返回值外只保留当前和前两块的有界文本，不做两两比较。
    """
    results: list[tuple[int, str]] = []
    recent: deque[set[tuple[str, str]]] = deque(maxlen=2)
    for index, (title, body) in enumerate(blocks):
        heading = title[:_FIELD_LIMIT].strip()
        prefix = body[:_FIELD_LIMIT].lstrip()
        if (
            _EXCERPT.search(heading)
            or _EXCERPT.match(prefix)
            or prefix.startswith("模型总结未完成，以下按原文顺序保留")
        ):
            recent.clear()
            continue
        title, body = _visible(title), _visible(body)
        issues: set[str] = set()
        seen: set[tuple[str, str]] = set()
        for is_body, text in ((False, title), (True, body)):
            for match in _SENTENCE.finditer(text):
                sentence = match[0].strip()
                if _WINDOW.search(sentence):
                    issues.add("window")
                if _SPEAKER.search(sentence):
                    issues.add("speaker")
                if _checklist(sentence.removesuffix("。")):
                    issues.add("checklist")
                if is_body and (key := _comparable(sentence, 16)):
                    if ("sentence", key) in seen:
                        issues.add("repeat")
                    seen.add(("sentence", key))
        for paragraph in body.splitlines():
            if key := _comparable(paragraph, 10):
                if ("body", key) in seen:
                    issues.add("repeat")
                seen.add(("body", key))
        if full := _comparable(body, 10):
            seen.add(("body", full))
            if full == _comparable(title, 10):
                issues.add("repeat")
        if any(not seen.isdisjoint(previous) for previous in recent):
            issues.add("repeat")
        recent.append(seen)
        results.extend((index, reason) for reason in _REASONS if reason in issues)
    return results
