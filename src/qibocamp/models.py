"""Pydantic models for qibocamp."""

from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class NoteUpdate(NoteCreate):
    """A changed comment: its new content, and the timestamp of the one it replaces."""

    timestamp: AwareDatetime


class Note(BaseModel):
    model_config = ConfigDict(frozen=True)
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    timestamp: AwareDatetime
    author: str | None = None

    @field_validator("timestamp")
    @classmethod
    def normalize_timestamp(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)


class ProtocolFigure(BaseModel):
    id: str
    title: str
    data: list[dict[str, Any]] = Field(default_factory=list)
    layout: dict[str, Any] = Field(default_factory=dict)


class ProtocolSummary(BaseModel):
    id: str
    name: str
    category: str | None = "characterization"
    execution_time: str | None = None
    status: str = "success"
    num_figures: int = 0


class ProtocolDetail(BaseModel):
    id: str
    name: str
    category: str | None = "characterization"
    execution_time: str | None = None
    status: str = "success"
    html: str | None = ""
    figures: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    notes: list[Note] = Field(default_factory=list)


class QibocalStatus(BaseModel):
    installed: bool
    version: str | None = None
    source: Literal["pypi", "git", "local"] | None = None
    git_branch: str | None = None
    # The folder a local installation was made from.
    local_path: str | None = None


class QibocalOption(BaseModel):
    id: str
    label: str
    source: Literal["pypi", "git", "local"]
    version: str | None = None


class FolderEntry(BaseModel):
    name: str
    path: str
    # Whether the folder looks like a Python project: a pyproject.toml or setup.py.
    project: bool = False


class FolderListing(BaseModel):
    """The folders under an absolute path on the server, for picking one."""

    path: str
    parent: str | None = None
    entries: list[FolderEntry] = Field(default_factory=list)
    project: bool = False


class QibocalOptions(QibocalStatus):
    options: list[QibocalOption] = Field(default_factory=list)
    pypi_error: str | None = None
    git_branches: list[str] = Field(default_factory=list)
    git_default_branch: str | None = None
    github_error: str | None = None


class QibocalInstallRequest(BaseModel):
    option: str = Field(min_length=1, max_length=200)


class ReportSummary(BaseModel):
    id: str
    path: str
    title: str = ""
    date: str
    time: str | None = ""
    author: str | None = "Unknown"
    platform: str | None = "Unknown"
    targets: list[Any] = Field(default_factory=list)
    protocols: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    total_execution_time: str | None = None
    has_cached_report: bool = False
    has_old_platform: bool = False
    has_new_platform: bool = False
    # The server's own full-text index, for filtering in memory: never sent.
    search_index: str = Field(default="", exclude=True)


class ReportDetail(ReportSummary):
    history: Any | None = Field(default_factory=dict)
    platform_snapshot: dict[str, Any] | None = Field(default_factory=dict)
    protocols_summary: list[ProtocolSummary] = Field(default_factory=list)
    notes: list[Note] = Field(default_factory=list)


class ReportPathResponse(BaseModel):
    path: str
    is_absolute: bool


class PlatformDataResponse(BaseModel):
    report_id: str
    platform_name: str | None = None
    platform_type: str = "new"  # "old" or "new"
    has_old_platform: bool = False
    has_new_platform: bool = False
    parameters: dict[str, Any] | None = None
    calibration: dict[str, Any] | None = None


class PaginatedReportsResponse(BaseModel):
    items: list[ReportSummary]
    total: int
    page: int
    page_size: int
    total_pages: int


class ProtocolFrequency(BaseModel):
    name: str
    count: int


class PlatformFrequency(BaseModel):
    name: str
    count: int


class AuthorFrequency(BaseModel):
    name: str
    count: int


class TagFrequency(BaseModel):
    name: str
    count: int


class DateHistogramBin(BaseModel):
    date: str
    count: int


class VersionResponse(BaseModel):
    """`GET /api/version`: what the server is, for a client to check before relying on it."""

    version: str
    api_version: int
    commit: str | None = None
    features: list[str] = Field(default_factory=list)


class FilterStats(BaseModel):
    authors: list[str]
    tags: list[str] = Field(default_factory=list)
    protocols: list[ProtocolFrequency]
    date_histogram: list[DateHistogramBin]
    platforms: list[PlatformFrequency] = Field(default_factory=list)
    author_frequencies: list[AuthorFrequency] = Field(default_factory=list)
    tag_frequencies: list[TagFrequency] = Field(default_factory=list)
    total_reports: int = 0


class HealthResponse(BaseModel):
    status: str = "ok"
    server_name: str
    reports_count: int
    root_dir: str
    original_root_dir: str | None = None


class BulkActionRequest(BaseModel):
    action: str  # "label", "unlabel", "delete", "author"
    report_ids: list[str]
    label: str | None = None
    author: str | None = None


class BulkActionResponse(BaseModel):
    success: bool
    action: str
    affected: int
    message: str


class SingleLabelRequest(BaseModel):
    label: str = ""


class UpdateAuthorRequest(BaseModel):
    author: str


class DirectoryBreadcrumb(BaseModel):
    name: str
    path: str


class DirectoryEntry(BaseModel):
    name: str
    path: str
    has_subdirs: bool = False
    is_current: bool = False
    reports_count: int = 0


class ServerDirectoryInfo(BaseModel):
    original_root: str
    current_root: str
    relative_current: str
    reports_count: int = 0


class DirectoryBrowseResponse(BaseModel):
    original_root: str
    current_root: str
    current_browse_path: str
    parent_path: str | None = None
    breadcrumbs: list[DirectoryBreadcrumb] = Field(default_factory=list)
    directories: list[DirectoryEntry] = Field(default_factory=list)
    is_active_root: bool = False
    reports_count: int = 0


class ChangeDirectoryRequest(BaseModel):
    path: str = ""


class ArchiveMetadata(BaseModel):
    id: str
    name: str
    description: str = ""
    created_at: str
    filters: dict[str, Any] = Field(default_factory=dict)
    report_count: int = 0
    size_bytes: int = 0
    zip_filename: str = ""
    report_ids: list[str] = Field(default_factory=list)


class ArchiveReportIndexItem(BaseModel):
    id: str
    title: str = ""
    date: str = ""
    time: str | None = ""
    author: str | None = "Unknown"
    platform: str | None = "Unknown"
    protocols: list[str] = Field(default_factory=list)
    qubits: list[Any] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    size_bytes: int = 0


class ArchiveCreateRequest(BaseModel):
    report_ids: list[str]
    name: str | None = None
    description: str | None = None
    filters: dict[str, Any] | None = None
    remove_from_active: bool = True


class ArchiveRestoreRequest(BaseModel):
    report_ids: list[str] | None = None
    delete_after_restore: bool = False


class ArchiveUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None


class UserRole(str, Enum):
    VIEWER = "viewer"
    EDITOR = "editor"
    ADMIN = "admin"


class UserModel(BaseModel):
    id: str
    username: str
    role: str
    created_at: str


class UploadPolicy(BaseModel):
    """Who may upload reports to an authenticated server, beyond its administrators."""

    policy: Literal["admins", "editors", "viewers"] = "admins"
    users: list[str] = []


class UploadCapability(BaseModel):
    """Whether this caller may upload reports here: what a sender asks first."""

    accepted: bool
    auth_enabled: bool


class UploadResult(BaseModel):
    id: str
    name: str


class UserRoleUpdate(BaseModel):
    role: str


class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserModel


class RegisterRequest(BaseModel):
    invite_token: str
    username: str
    password: str


class InviteCreateRequest(BaseModel):
    role: str = "viewer"
    expires_in_hours: int | None = 168
    max_uses: int | None = None
    target_username: str | None = None


class InviteModel(BaseModel):
    token: str
    role: str
    target_username: str | None = None
    expires_at: str | None = None
    created_at: str
    created_by: str = "admin"
    used_count: int = 0
    max_uses: int | None = None


class InviteValidateResponse(BaseModel):
    valid: bool
    token: str
    role: str | None = None
    target_username: str | None = None
    expires_at: str | None = None
    server_name: str | None = None
    detail: str | None = None


class PasswordResetCreateRequest(BaseModel):
    user_id: str


class PasswordResetModel(BaseModel):
    token: str
    username: str
    user_id: str
    expires_at: str | None = None
    created_at: str
    created_by: str = "admin"
    uses_count: int = 0


class AuthStatusResponse(BaseModel):
    auth_enabled: bool
    server_name: str
    has_users: bool = False


class AdminConfigResponse(BaseModel):
    auth_enabled: bool
    server_name: str
    root_dir: str
    original_root_dir: str
    reports_count: int
    users_count: int
    invites_count: int


class UploadTicket(BaseModel):
    """A ticket for one upload here, for another server to send a report with."""

    ticket: str
    expires_in: int
    max_bytes: int


class SendRequest(BaseModel):
    """Send a report from this server to another, with a ticket of the other."""

    url: str
    ticket: str
    protocols: list[str] | None = None
    lean: bool = False
