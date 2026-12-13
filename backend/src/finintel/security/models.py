"""Typed configuration and evidence models for image security gates."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScannerPolicy(_StrictModel):
    name: Literal["docker-scout"]
    accepted_versions: tuple[str, ...]
    format: Literal["sarif"]
    default_platform: str
    report_dir: str
    manifest_file: str


class ImagePolicy(_StrictModel):
    repository: str


class RulePolicy(_StrictModel):
    critical: Literal["block"]
    high_fixed: Literal["block"]
    high_unfixed: Literal["approved_exception"]
    medium: Literal["report"]
    low: Literal["report"]
    unknown: Literal["block"]


class ExceptionPolicy(_StrictModel):
    file: str
    max_validity_days: int
    approver_role: str


class VexPolicy(_StrictModel):
    approved_directory: str
    allowed_justifications: tuple[str, ...]


class SecurityPolicy(_StrictModel):
    version: str
    scanner: ScannerPolicy
    images: dict[str, ImagePolicy]
    rules: RulePolicy
    exceptions: ExceptionPolicy
    vex: VexPolicy
    result_file: str


class ScannedImage(_StrictModel):
    tag: str
    image_digest: str
    architecture: str
    size_bytes: int
    report: str
    report_sha256: str


class ScanManifest(_StrictModel):
    version: str
    generated_at: datetime
    scanner_version: str
    platform: str
    images: dict[str, ScannedImage]


class VulnerabilityException(_StrictModel):
    id: str = Field(min_length=1)
    status: Literal["proposed", "approved", "rejected", "revoked"]
    cve: str = Field(min_length=1)
    component: str = Field(min_length=1)
    version: str = Field(min_length=1)
    image_digest: str = Field(min_length=1)
    architecture: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    impact: str = Field(min_length=1)
    compensating_control: str = Field(min_length=1)
    approved_by: str | None = Field(default=None, min_length=1)
    approval_role: str | None = Field(default=None, min_length=1)
    approved_at: datetime | None = None
    expires_on: date | None = None


class ExceptionDocument(_StrictModel):
    version: str
    exceptions: tuple[VulnerabilityException, ...]


class VexEvidence(_StrictModel):
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    observation: str = Field(min_length=1)


class VexStatement(_StrictModel):
    cve: str = Field(min_length=1)
    component: str = Field(min_length=1)
    version: str = Field(min_length=1)
    image_digest: str = Field(min_length=1)
    architecture: str = Field(min_length=1)
    status: Literal["not_affected", "affected", "fixed", "under_investigation"]
    justification: str | None = None
    reviewed_by: str = Field(min_length=1)
    reviewed_at: datetime
    evidence: tuple[VexEvidence, ...]


class VexDocument(_StrictModel):
    version: str
    statements: tuple[VexStatement, ...]


class GateFinding(_StrictModel):
    image: str
    cve: str
    severity: str
    component: str
    version: str
    fixed_version: str | None
    source_url: str | None
    disposition: Literal["blocked", "exception", "vex_not_affected", "report_only"]
    reason: str


class GateResult(_StrictModel):
    version: str
    platform: str
    evaluated_at: datetime
    passed: bool
    image_counts: dict[str, dict[str, int]]
    findings: tuple[GateFinding, ...]
    violations: tuple[str, ...]
    proposed_exceptions: int
    approved_exceptions_used: int
    vex_statements_applied: int
