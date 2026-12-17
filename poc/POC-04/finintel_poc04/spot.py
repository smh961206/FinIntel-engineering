"""从封存的机器候选生成独立抽检页。"""

import html
import os
from pathlib import Path

from finintel_poc04.chart_review import WIDTHS
from finintel_poc04.desk import FIELDS, Desk, clean, materials
from finintel_poc04.listening import ROOT, digest

FOCUS = {
    "B3-p001-03": "融资融券、逆周期、版本号与专项行动",
    "B1-clip-16": "科创50 与后面的“一点”是否被合并",
    "B2-v2-03": "铠侠名称与两组连续数字",
    "B2-v2-07": "恒科、恒指及重复否定词",
    "B2-v1-07": "金融或金龙、恒科低点和日期",
    "C3-021": "七十四页或其他读音",
    "C3-026": "挨批或 IP、丢工作前的语气",
    "C2-035": "受惠或收费、金额和数量",
    "C1-029": "恒科与恒指是否创新低，留意末尾截断",
    "C3-008": "姓名和多次变动的天数",
    "B2-v1-03": "未改稿对照，核对 ETF 流入金额与起始日期",
    "B2-v2-05": "未改稿对照，核对点位和“不是推荐”",
    "B3": "两路均未匹配，放大检查紫色虚线小字",
    "B10": "两路均未匹配，区分支撑和压力",
    "B5": "跨页核对单位、负号、归母行和报告期",
    "B7": "核对代码前导零，区分目标价与当前价",
}


def build(desk: Desk, out: Path, script: str) -> None:
    cards = []
    for group, items in desk.groups.items():
        for item in items:
            k = item.key
            entry = desk.get(group, 0, item)
            if entry.status != "draft" or not item.path.is_file():
                raise ValueError(f"机器材料异常 {k}")
            clean(entry.model_copy(update={"status": "done"}), WIDTHS.get(k, 0))
            if k not in FOCUS:
                continue
            path = html.escape(os.path.relpath(item.path, out.parent))
            if group == "chart":
                media = f'''<a href="{path}" target="_blank" rel="noopener">
<img src="{path}" alt="点击查看原图"></a>'''
                candidate = "　".join(
                    f"{name} {val}（{unit}）"
                    for name, val, unit in zip(
                        FIELDS[k].split(), entry.values[::2], entry.values[1::2], strict=True
                    )
                )
                original = item.prompt
            else:
                media = f'<audio controls preload="none" src="{path}"></audio>'
                candidate = entry.values[0] + "　候选实体 " + entry.values[1]
                original = item.hint
            cards.append(
                (
                    list(FOCUS).index(k),
                    f"""<article data-key="{k}"><b>{k}　{FOCUS[k]}</b>
            {media}<p>{html.escape(original)}</p><strong>机器候选</strong>　{html.escape(candidate)}
            <p>{html.escape(entry.note)}</p>
            <textarea aria-label="修正或疑点" 
placeholder="如有错误，写下正确片段或读数。听不清可写明疑点。"></textarea>
            <div><button>确认候选</button><button>已纠正</button><button>存疑</button><button>撤销选择</button></div></article>""",
                )
            )
    if len(desk.entries) != 112 or sorted(i for i, _ in cards) != list(range(len(FOCUS))):
        raise ValueError("抽检集或全量机器记录不完整")
    body = "".join(c for _, c in sorted(cards))
    version = digest(desk.version + body)
    out.write_text(f"""<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FinIntel · 人工重点抽检</title><style>
body{{font:16px/1.7 system-ui;margin:auto;max-width:850px;
background:#eef3f6;color:#17334b;padding:12px}}
header,article{{padding:18px;background:white;border-radius:15px;margin-bottom:16px;scroll-margin-top:135px}}
header{{position:sticky;top:0;z-index:2;border-bottom:2px solid #167665}}
button{{
cursor:pointer;padding:9px;border-radius:8px;border:0;margin:4px;font-size:15px}}

button[aria-pressed=true],#export{{background:#12695e;color:white}}
img,audio,textarea{{display:block;width:100%;box-sizing:border-box;margin:12px 0}}
textarea{{padding:12px;font:inherit}}p{{color:#56697e}}strong{{color:#12695e}}
</style><h1>人工重点抽检</h1>12 段音频 · 4 张图　
请对照原音或点击原图，检查候选文字、实体和单位。存疑项单列。
结果仅保存在此浏览器，请导出留存。此抽检不计独立盲听。

<header><div id="summary"></div><button id="next">下一条待检</button>
<button id="export">导出记录 ↓</button>
<span role="status"></span></header>
<main id="{version}">{body}</main><script>{script}</script></html>""")


if __name__ == "__main__":
    folder = ROOT / "codex-review-v1"
    js = Path(__file__).resolve().parents[1] / "artifacts/spot.js"
    build(Desk(materials(), folder), folder / "重点抽检.html", js.read_text())
