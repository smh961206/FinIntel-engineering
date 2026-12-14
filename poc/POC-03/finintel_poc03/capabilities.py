from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from .models import (
    CapabilityEvidence,
    CapabilityMatrix,
    EvidenceScope,
    MatrixStatus,
    Platform,
)

NO_AUTH = "NO_EXPLICIT_PLATFORM_AUTHORIZATION"
UNKNOWN_VERSION = "UNKNOWN_PENDING_STAGE_B"


def _row(
    platform: Platform,
    capability: str,
    status: MatrixStatus,
    scope: EvidenceScope,
    evidence: tuple[str, ...],
    limitations: tuple[str, ...],
) -> CapabilityEvidence:
    return CapabilityEvidence(
        capability=capability,
        platform=platform,
        status=status,
        scope=scope,
        evidence=evidence,
        limitations=limitations,
        observed_latency_ms=None,
        platform_version=UNKNOWN_VERSION,
        authorization_reference=(
            NO_AUTH if scope == EvidenceScope.REAL_AUTH_REQUIRED else "NO_REAL_CREDENTIAL_USED"
        ),
    )


def build_platform_matrix(platform: Platform) -> CapabilityMatrix:
    blocked = (
        "阶段A仅验证Fake契约；真实账号、内容范围与请求上限未授权。",
        "不得把Fake响应解释为平台能力。",
    )
    rows: list[CapabilityEvidence] = [
        _row(
            platform,
            "official_login_page",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("docs/development/poc/POC-03/real-authorization-checklist.md",),
            blocked,
        ),
        _row(
            platform,
            "qr_authorization_state_machine",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            (
                "poc/POC-03/tests/test_auth.py",
                "docs/development/poc/POC-03/evidence/offline-tests.txt",
            ),
            (*blocked, "离线状态机已通过，真实二维码流程未执行。"),
        ),
        _row(
            platform,
            "encrypted_storage_state",
            MatrixStatus.PARTIAL_PASS,
            EvidenceScope.OFFLINE_FAKE,
            (
                "poc/POC-03/tests/test_auth.py",
                "docs/development/poc/POC-03/evidence/offline-tests.txt",
            ),
            (
                "AES-256-GCM 文件格式、AAD、0600、无明文已离线验证。",
                "真实 Playwright storage_state 保存/恢复未授权测试。",
            ),
        ),
        _row(
            platform,
            "browser_and_container_restart_session",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            (
                "docs/development/poc/POC-03/evidence/browser-smoke.txt",
                "docs/development/poc/POC-03/real-authorization-checklist.md",
            ),
            (*blocked, "容器 Chromium sandbox smoke 不等于平台会话恢复。"),
        ),
        _row(
            platform,
            "cookie_expiry_and_permission_denied",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("poc/POC-03/tests/test_errors.py",),
            (*blocked, "离线错误映射已验证，真实Cookie失效/权限拒绝未测试。"),
        ),
        _row(
            platform,
            "creator_identity",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("poc/POC-03/tests/test_adapters.py",),
            blocked,
        ),
        _row(
            platform,
            "live_status_monitoring",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("poc/POC-03/tests/test_adapters.py",),
            (*blocked, "Fake LIVE/OFFLINE/UNKNOWN DTO规范化，不代表平台状态可用。"),
        ),
        _row(
            platform,
            "authorized_live_media_and_adr013_protocol",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            (
                "poc/POC-03/tests/test_adapters.py",
                "docs/adr/ADR-013.md",
            ),
            (*blocked, "真实协议、CDN、编码、单上游Spool兼容未验证。"),
        ),
        _row(
            platform,
            "publication_discovery_and_detail",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("poc/POC-03/tests/test_adapters.py",),
            blocked,
        ),
        _row(
            platform,
            "historical_pagination_incremental_cursor_pinned",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            (
                "poc/POC-03/tests/test_monitoring.py",
                "docs/development/poc/POC-03/evidence/offline-tests.txt",
            ),
            (*blocked, "Fake分页/置顶/失败不推进游标已验证，真实平台分页未测试。"),
        ),
        _row(
            platform,
            "platform_link_import",
            MatrixStatus.BLOCKED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            (
                "poc/POC-03/tests/test_links.py",
                "docs/development/poc/POC-03/evidence/offline-tests.txt",
            ),
            (
                *blocked,
                "仅支持平台规范直链；域名/HTTPS/userinfo/端口离线校验已验证，"
                "规范直链真实导入未测试。短链按ADR-033明确不支持。",
            ),
        ),
        _row(
            platform,
            "collection_security_cap11",
            MatrixStatus.PARTIAL_PASS,
            EvidenceScope.OFFLINE_FAKE,
            (
                "poc/POC-03/finintel_poc03/capture_security.py",
                "poc/POC-03/tests/test_capture_security.py",
                "poc/POC-03/tests/test_links.py",
                "poc/POC-03/tests/test_auth.py",
                "docs/development/poc/POC-03/evidence/browser-smoke.txt",
            ),
            (
                "离线已覆盖平台Storage State作用域、凭证与URL脱敏、"
                "恶意媒体拒绝、SecretStr和无平台写操作接口。",
                "离线已覆盖Chromium固定地址出口代理；短链不支持，linux/amd64 QEMU仿真"
                "通过，真实平台后台网络和部署网络仍待验证。真实403不是公开目标业务的"
                "验收门槛。",
            ),
        ),
        _row(
            platform,
            "real_request_latency_and_platform_version",
            MatrixStatus.NOT_TESTED,
            EvidenceScope.REAL_AUTH_REQUIRED,
            ("docs/development/poc/POC-03/real-authorization-checklist.md",),
            ("真实请求耗时、平台版本、限频响应和Retry-After均未测试。",),
        ),
    ]
    if platform == Platform.BILIBILI:
        rows.extend(
            [
                _row(
                    platform,
                    "video_parts",
                    MatrixStatus.BLOCKED,
                    EvidenceScope.REAL_AUTH_REQUIRED,
                    ("poc/POC-03/tests/test_adapters.py",),
                    (*blocked, "Fake 分 P 规范化通过，真实可得性未测试。"),
                ),
                _row(
                    platform,
                    "article_and_text_post",
                    MatrixStatus.BLOCKED,
                    EvidenceScope.REAL_AUTH_REQUIRED,
                    ("poc/POC-03/tests/test_adapters.py",),
                    blocked,
                ),
            ]
        )
    else:
        rows.extend(
            [
                _row(
                    platform,
                    "image_text_and_text_post",
                    MatrixStatus.BLOCKED,
                    EvidenceScope.REAL_AUTH_REQUIRED,
                    ("poc/POC-03/tests/test_adapters.py",),
                    blocked,
                ),
                _row(
                    platform,
                    "article_and_video_parts",
                    MatrixStatus.NOT_TESTED,
                    EvidenceScope.REAL_AUTH_REQUIRED,
                    ("docs/development/poc/POC-03/real-authorization-checklist.md",),
                    ("不得假设抖音提供与B站相同的文章或分 P 能力。",),
                ),
            ]
        )
    return CapabilityMatrix(
        platform=platform,
        generated_at=datetime.now(UTC),
        environment="POC-03 StageA offline fake + Playwright container smoke",
        rows=tuple(rows),
    )


def write_platform_matrices(output: Path) -> dict[str, Path]:
    output.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    for platform in Platform:
        matrix = build_platform_matrix(platform)
        path = output / f"{platform.value}.capability-matrix.json"
        path.write_text(
            matrix.model_dump_json(indent=2) + "\n",
            encoding="utf-8",
        )
        paths[platform.value] = path
    return paths


def matrix_summary(matrix: CapabilityMatrix) -> dict[str, int]:
    summary = {status.value: 0 for status in MatrixStatus}
    for row in matrix.rows:
        summary[row.status.value] += 1
    return summary


def load_matrix(path: Path) -> CapabilityMatrix:
    return CapabilityMatrix.model_validate(json.loads(path.read_text(encoding="utf-8")))
