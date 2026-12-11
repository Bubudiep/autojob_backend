"""Registry các resource REST: một chỗ khai báo → sinh serializer, viewset, URL, signal realtime.

Quy tắc quyền (theo `User.role` của tài khoản trong công ty hiện tại):
- owner / admin : toàn quyền trong công ty.
- staff         : đọc/ghi mọi resource không `admin_only`. (Phân quyền chi tiết theo
                  nhà máy / người tuyển: task AJ-205.)
- worker        : chỉ đọc dữ liệu của chính mình (`worker_path`) hoặc resource `public`;
                  chỉ ghi được resource `worker_writable` và luôn bị gán về hồ sơ của mình.
"""

from dataclasses import dataclass, field

from django.db.models import Model

from apps.approvals import models as approvals
from apps.audit import models as audit
from apps.chat import models as chat
from apps.companies import models as companies
from apps.content import models as content
from apps.office import models as office
from apps.payroll import models as payroll
from apps.workforce import models as workforce


@dataclass(frozen=True)
class Resource:
    key: str  # tên URL + tên sự kiện realtime: /api/<key>/  ·  event "<key>.created"
    model: type[Model]
    search: tuple[str, ...] = ()
    filters: tuple[str, ...] = ()  # ?field=value (so khớp chính xác)
    ordering: tuple[str, ...] = ("created_at",)
    worker_path: str | None = None  # đường tới User của NLĐ, vd "worker__user"
    public: bool = False  # worker đọc được toàn bộ (trong công ty)
    worker_writable: bool = False
    admin_only: bool = False  # chỉ owner/admin (đọc + ghi)
    admin_write: bool = False  # mọi người đọc (theo quy tắc trên), chỉ admin ghi
    read_only_fields: tuple[str, ...] = field(default_factory=tuple)
    # Field User được gán = người đang gọi API khi tạo mới mà client không gửi
    creator_fields: tuple[str, ...] = ("created_by", "requested_by", "creator")


RESOURCES: list[Resource] = [
    # --- Lao động & nhà máy ---
    Resource("workers", workforce.Worker,
             search=("full_name", "uid", "employee_code", "phone", "cccd"),
             filters=("status", "approval_status", "user"),
             ordering=("full_name", "uid", "created_at"), worker_path="user"),
    Resource("cccd-versions", workforce.CccdVersion, filters=("worker", "is_current"), worker_path="worker__user"),
    Resource("factories", workforce.Factory, search=("name", "code"), filters=("status",),
             ordering=("name",), public=True, admin_write=True),
    Resource("factory-managers", workforce.FactoryManager, filters=("factory", "staff", "status"), admin_write=True),
    Resource("recruitment-entities", workforce.RecruitmentEntity, search=("name",), filters=("status",),
             ordering=("name",), admin_write=True),
    Resource("recruitment-areas", workforce.RecruitmentArea, search=("name",), ordering=("name",),
             public=True, admin_write=True),
    Resource("employment-histories", workforce.EmploymentHistory,
             search=("worker_name_snapshot", "employee_code", "uid", "worker_cccd_snapshot"),
             filters=("worker", "factory", "status", "recruiter_staff", "main_house"),
             ordering=("join_date", "leave_date", "created_at"), worker_path="worker__user"),
    # --- Chấm công / lương / tạm ứng ---
    Resource("attendance-records", payroll.AttendanceRecord, filters=("worker", "date", "shift"),
             ordering=("date",), worker_path="worker__user", worker_writable=True),
    Resource("attendance-batches", payroll.AttendanceBatch, filters=("month",), ordering=("month", "round_no"),
             admin_write=True),
    Resource("attendance-items", payroll.AttendanceItem, filters=("batch", "worker", "month"),
             ordering=("month", "round_no"), worker_path="worker__user"),
    Resource("salary-batches", payroll.SalaryBatch, filters=("month",), ordering=("month", "round_no"),
             admin_write=True),
    Resource("salary-items", payroll.SalaryItem, filters=("batch", "worker", "month"),
             ordering=("month", "round_no"), worker_path="worker__user"),
    Resource("advances", payroll.Advance, search=("full_name", "employee_code", "phone"),
             filters=("worker", "status", "recruiter", "recovery_status", "disbursed"),
             worker_path="worker__user", worker_writable=True),
    Resource("salary-holds", payroll.SalaryHold, search=("worker_name", "employee_code"),
             filters=("worker", "status", "staff", "factory"), worker_path="worker__user",
             creator_fields=("staff",)),
    # --- Phê duyệt ---
    Resource("approval-requests", approvals.ApprovalRequest, search=("title",), filters=("status", "creator")),
    Resource("approval-responses", approvals.ApprovalResponse, filters=("request", "admin", "status")),
    Resource("complaints", approvals.Complaint, filters=("worker", "status", "type"),
             worker_path="worker__user", worker_writable=True),
    # --- Nội dung ---
    Resource("recruitments", content.Recruitment, search=("company_name", "area"), filters=("is_active",),
             public=True, admin_write=True),
    Resource("guides", content.Guide, search=("title",), ordering=("order",), public=True, admin_write=True),
    Resource("guide-documents", content.GuideDocument, search=("title",), ordering=("order",),
             public=True, admin_write=True),
    Resource("transport-contacts", content.TransportContact, search=("title", "carrier_name"),
             public=True, admin_write=True),
    # --- Chat ---
    Resource("chat-rooms", chat.ChatRoom, search=("name",), ordering=("name",), public=True, admin_write=True),
    Resource("chat-room-members", chat.ChatRoomMember, filters=("room", "user"), public=True, admin_write=True),
    Resource("chat-join-requests", chat.ChatJoinRequest, filters=("room", "user", "status"),
             worker_path="user", worker_writable=True),
    Resource("chat-messages", chat.ChatMessage, filters=("room", "user"), public=True, worker_writable=True,
             read_only_fields=("user",)),
    # --- Văn phòng admin ---
    Resource("notebook-categories", office.NotebookCategory, ordering=("name",), admin_only=True),
    Resource("notebook-entries", office.NotebookEntry, search=("other_person", "note"),
             filters=("category", "status", "worker", "date"), ordering=("date", "created_at"), admin_only=True),
    Resource("work-progress-tabs", office.WorkProgressTab, ordering=("position",), admin_only=True),
    Resource("work-progress-statuses", office.WorkProgressStatus, filters=("tab",), ordering=("position",),
             admin_only=True),
    Resource("work-progress-tasks", office.WorkProgressTask, filters=("tab", "status"), ordering=("position",),
             admin_only=True),
    # --- Hệ thống ---
    Resource("action-logs", audit.StaffActionLog, search=("target_collection", "note"),
             filters=("actor", "action", "target_collection", "target_user"), admin_only=True),
    Resource("uid-counters", companies.UidCounter, filters=("counter_type",), admin_only=True),
]

BY_MODEL: dict[type[Model], Resource] = {r.model: r for r in RESOURCES}
