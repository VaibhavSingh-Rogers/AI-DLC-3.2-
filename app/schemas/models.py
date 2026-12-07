from typing import Literal
from pydantic import BaseModel, Field

class Approval(BaseModel):
    approved: bool
    comment: str = ""
    approver: str = "human"
    approval_type: Literal["architecture_approval", "implementation_review", "code_approval", "completion_decision", "quality_review"] | None = None
    change_digest: str | None = None
    context_version: str | None = Field(default=None, max_length=100)
    action: Literal["create_pr", "skip_pr", "revise", "revalidate", "refresh_context", "fix_all", "fix_selected", "ignore_findings", "recheck_quality", "close_quality_review"] | None = None
    finding_ids: list[str] = Field(default_factory=list, max_length=5000)
    target_branch: str | None = Field(default=None, max_length=240)

class WorkflowRequest(BaseModel):
    jira_key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*-\d+$", max_length=100)
    repository: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", max_length=200)
    story: str | None = None
    stack: str | None = None
    target: str | None = None
    module_path: str | None = Field(default=None, max_length=240)
    branch_mode: Literal["new", "existing"] = "new"
    branch_name: str | None = Field(default=None, min_length=1, max_length=240)
    base_branch: str | None = Field(default=None, min_length=1, max_length=240)
    model: str = Field(default="auto", min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_.:/-]+$")
    sonar_mode: Literal["auto", "required", "off"] = "auto"
    max_changed_files: int = Field(default=250, ge=1, le=5000)
    allowed_paths: list[str] = Field(default_factory=list, max_length=100)

    review_before_validation: bool = False
    rag_enabled: bool = False
    figma_source: Literal["rest", "offline"] = "rest"
    figma_urls: list[str] = Field(default_factory=list, max_length=8)
    figma_snapshot_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
