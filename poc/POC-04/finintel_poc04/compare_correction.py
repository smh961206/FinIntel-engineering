"""按实际发送的目标原文对齐 V2/V3，离线重放，输出本机 Markdown。"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from finintel_poc04.context_v3 import assess, prepare
from finintel_poc04.correction import ROOT as PROJECT
from finintel_poc04.correction import preview, sha
from finintel_poc04.listening import ROOT, load_clips


def verified_results(
    folder: Path, version: str, examples: list[dict[str, Any]]
) -> Iterator[dict[str, Any]]:
    run = folder / f"poc04-correction-{version}-20261217-01"
    evidence = (
        PROJECT.parents[1]
        / f"docs/development/poc/POC-04/evidence/correction-{version}-20261217-01.json"
    )
    report = json.loads(evidence.read_text())
    cfg = json.loads((run / "config.json").read_text())
    if report["system_hash"] != sha(cfg["system"]) or report["schema_hash"] != sha(
        json.dumps(cfg["schema"], sort_keys=True)
    ):
        raise ValueError("提示或契约版本不符")
    logs = (run / "log.jsonl").read_text().splitlines()
    if len(logs) != 24:
        raise ValueError("回执数量异常")
    for case, user, event, call in zip(
        examples, cfg["inputs"], logs[1::2], report["calls"], strict=True
    ):
        data = json.loads(user)
        response = json.loads(event)["result"]["value"]
        if (
            data["payload"]["segments"] != [case["segment"]]
            or sha(user) != call["input_hash"]
            or sha(json.dumps(response, sort_keys=True)) != call["result_hash"]
        ):
            raise ValueError("非同一原稿或回执已变化")
        raw = case["segment"]["raw_text"]
        args = (case["segment"]["segment_ref"], raw, sha(raw), response)
        if version == "v3":
            if data["payload"]["context"] != case["context"] or any(
                data[k] != case[k] for k in ("glossary", "creator_context")
            ):
                raise ValueError("本地词条或上下文已变化")
            result = assess(*args, case)
        else:
            result = preview(*args)
        if result["preview"]["segments"][0]["corrected_text"] != raw:
            raise ValueError("出现未经审核的自动修改")
        yield result


def read_run(folder: Path, version: str, examples: list[dict[str, Any]]) -> list[str]:
    columns = []
    for result in verified_results(folder, version, examples):
        entries = []
        for item in result["review"]:
            p = item["proposal"]
            suffix = "（不确定）" if p["uncertain"] else ""
            entry = f"{p['original']} → {p['replacement']}{suffix}"
            entries.append(entry.replace("|", "｜").replace("\n", " ").replace("<", "＜"))
        columns.append("<br>".join(entries) or "无")
    return columns


def main() -> None:
    folder = ROOT / "correction-01"
    cases = prepare(ROOT)
    audio = {clip.result.text: clip.path for clip in load_clips(ROOT)}
    v2, v3 = (read_run(folder, v, cases) for v in ("v2", "v3"))
    print("# PT-002 同一原稿候选对比\n")
    print("仅供复听，未采用任何候选。独立盲听前请勿查看。点击编号播放目标片段。\n")
    print("|编号|相邻片段数|V2|V3|\n|---|---:|---|---|")
    for case, a, b in zip(cases, v2, v3, strict=True):
        row = case["segment"]
        link = f"[{row['segment_ref']}](../{audio[row['raw_text']]})"
        print(f"|{link}|{len(case['context'])}|{a}|{b}|")


if __name__ == "__main__":
    main()
