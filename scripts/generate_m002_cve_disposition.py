"""Generate the M0-02 maintenance-image High/Critical disposition matrix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
BEFORE = (
    ROOT / "docs/development/M0-02/evidence/image-scans/"
    "before-remediation/maintenance-base-linux-arm64.sarif.json"
)
AFTER = (
    ROOT / "docs/development/supply-chain/reports/image-scans/current/"
    "maintenance-linux-arm64.sarif.json"
)
JSON_OUTPUT = ROOT / "docs/development/M0-02/cve-disposition.json"
MD_OUTPUT = ROOT / "docs/development/M0-02/cve-disposition.md"


def parse_purl(value: str) -> tuple[str, str]:
    normalized = unquote(value.partition("?")[0]).removeprefix("pkg:")
    name, _, version = normalized.rsplit("/", 1)[-1].rpartition("@")
    return name, version


def findings(path: Path) -> list[dict[str, Any]]:
    document = json.loads(path.read_text(encoding="utf-8"))
    run = document["runs"][0]
    rules = run["tool"]["driver"]["rules"]
    output: list[dict[str, Any]] = []
    for result in run["results"]:
        rule = rules[result["ruleIndex"]]
        properties = rule.get("properties", {})
        severity = str(properties.get("cvssV3_severity", "unknown")).lower()
        if severity not in {"critical", "high", "unknown"}:
            continue
        purls = properties.get("purls", [])
        if not purls:
            raise RuntimeError(f"{result['ruleId']} has no component purl")
        component, version = parse_purl(purls[0])
        output.append(
            {
                "cve": result["ruleId"],
                "severity": severity,
                "component": component,
                "version": version,
                "fixed_version": properties.get("fixed_version"),
                "source_url": rule.get("helpUri"),
            }
        )
    return output


def main() -> None:
    before = findings(BEFORE)
    after = findings(AFTER)
    after_keys = {(item["cve"], item["component"]) for item in after}
    deduplicated: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for item in before:
        key = (
            str(item["cve"]),
            str(item["component"]),
            str(item["version"]),
            str(item["severity"]),
        )
        deduplicated[key] = item

    entries: list[dict[str, Any]] = []
    for item in sorted(
        deduplicated.values(),
        key=lambda row: (
            {"critical": 0, "high": 1, "unknown": 2}[str(row["severity"])],
            str(row["cve"]),
            str(row["component"]),
        ),
    ):
        present_after = (item["cve"], item["component"]) in after_keys
        entries.append(
            {
                **item,
                "before_image": (
                    "postgres:17.12-bookworm@"
                    "sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7"
                ),
                "final_image": (
                    "finintel-maintenance:linux-arm64@"
                    "sha256:ad581da1618ccbcd8aaa4f69f7412f05c1d1484980fe97d8020564f7a13afe08"
                ),
                "architecture": "linux/arm64",
                "status": ("STILL_PRESENT_BLOCK" if present_after else "ELIMINATED_BY_SLIM_BASE"),
                "evidence": "Docker Scout SARIF before/after; no VEX or exception",
            }
        )

    JSON_OUTPUT.write_text(
        json.dumps(
            {
                "version": "1.0",
                "before_raw_findings": len(before),
                "before_unique_components_cves": len(entries),
                "after_blocking_findings": len(after),
                "entries": entries,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        "# M0-02 维护镜像 High/Critical 逐 CVE 处置",
        "",
        f"- 修复前原始 High/Critical/Unknown 发现：{len(before)}",
        f"- 去重后 CVE/组件行：{len(entries)}",
        f"- 修复后仍阻塞发现：{len(after)}",
        "- 策略例外：0；VEX：0；人工豁免：未提出",
        "",
        "| CVE | 严重性 | 组件 | 版本 | 修复版本 | 最终状态 | 上游公告 |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in entries:
        source = str(item["source_url"] or "")
        source_link = f"[Docker Scout]({source})" if source else "N/A"
        lines.append(
            "| "
            + " | ".join(
                [
                    str(item["cve"]),
                    str(item["severity"]),
                    f"`{item['component']}`",
                    f"`{item['version']}`",
                    f"`{item['fixed_version'] or 'not fixed'}`",
                    str(item["status"]),
                    source_link,
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "修复方式是删除 PostgreSQL server/Go 工具链，改用固定 digest 的 Ubuntu 24.04",
            "基础层，并按精确版本安装仅为客户端的 `postgresql-client-17`。完整未过滤",
            "before/after SARIF 保存在 `evidence/image-scans/`，本表不能替代原始报告。",
        ]
    )
    MD_OUTPUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"PASS: wrote {len(entries)} disposition rows; {len(after)} blocking findings remain")


if __name__ == "__main__":
    main()
