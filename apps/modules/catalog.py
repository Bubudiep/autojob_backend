"""Danh mục ứng dụng mặc định — khớp với registry của NewFrontend (NewFrontend/src/apps/registry.tsx).

`key` là khoá nối giữa backend và frontend: frontend chỉ hiện app có key nằm trong registry của nó.
roles rỗng = mọi vai trò. is_core = luôn bật, công ty không tắt được.
"""

STAFF = ["owner", "admin", "staff"]
ADMIN = ["owner", "admin"]

DEFAULT_APPS = [
    # key, tên, nhóm, icon (react-icons/lu), roles, is_core, mô tả
    ("dashboard", "Tổng quan", "", "LuLayoutDashboard", [], True,
     "Số liệu nhanh của công ty: lao động đang làm, tạm ứng chờ duyệt, yêu cầu mới."),
    ("workers", "Người lao động", "Lao động", "LuUsers", STAFF, False,
     "Hồ sơ người lao động: thông tin cá nhân, CCCD, ngân hàng, trạng thái đi làm."),
    ("employment", "Lịch sử đi làm", "Lao động", "LuHistory", [], False,
     "Quá trình làm việc của từng người tại các nhà máy: ngày vào, ngày nghỉ, vị trí."),
    ("factories", "Nhà máy & đối tác", "Lao động", "LuFactory", STAFF, False,
     "Danh sách nhà máy, đối tác cung ứng lao động và thông tin liên hệ."),
    ("attendance", "Chấm công", "Công & lương", "LuCalendarCheck", [], False,
     "Chấm công theo ngày / tháng, nhập giờ công từ file Excel."),
    ("payroll", "Check công / lương", "Công & lương", "LuWallet", [], False,
     "Bảng lương theo tháng, người lao động tự xem và đối chiếu công."),
    ("advances", "Tạm ứng", "Công & lương", "LuHandCoins", [], False,
     "Đề nghị tạm ứng, duyệt, giải ngân bằng QR chuyển khoản và theo dõi thu hồi."),
    ("salary-holds", "Giữ lương", "Công & lương", "LuPiggyBank", [], False,
     "Các khoản giữ lương và lịch hoàn trả."),
    ("rankings", "Xếp hạng giờ công", "Công & lương", "LuTrophy", ADMIN, False,
     "Nhập giờ HC / TC theo tháng, xếp hạng người lao động theo giờ công và thâm niên."),
    ("approvals", "Phê duyệt", "Yêu cầu", "LuClipboardCheck", STAFF, False,
     "Duyệt tài khoản mới và các yêu cầu cần xác nhận."),
    ("complaints", "Khiếu nại", "Yêu cầu", "LuMessageSquareWarning", [], False,
     "Người lao động gửi khiếu nại, nhân sự tiếp nhận và phản hồi."),
    ("recruitment", "Tin tuyển dụng", "Thông tin", "LuBriefcase", [], False,
     "Đăng tin tuyển dụng hiển thị cho người lao động."),
    ("guides", "Hướng dẫn & liên hệ", "Thông tin", "LuBookOpen", [], False,
     "Hướng dẫn sử dụng, thông tin liên hệ của công ty."),
    ("chat", "Trò chuyện", "Thông tin", "LuMessageSquare", [], False,
     "Nhắn tin thời gian thực giữa nhân sự và người lao động."),
    ("notebook", "Sổ tay", "Văn phòng", "LuNotebookPen", ADMIN, False,
     "Ghi chép nội bộ của ban quản trị."),
    ("work-progress", "Tiến độ công việc", "Văn phòng", "LuListTodo", ADMIN, False,
     "Theo dõi đầu việc và tiến độ của văn phòng."),
    ("files", "Tài liệu", "Văn phòng", "LuFolderOpen", STAFF, False,
     "Kho tài liệu, hợp đồng, biểu mẫu của công ty."),
    ("members", "Tài khoản", "Hệ thống", "LuUserCog", ADMIN, False,
     "Quản lý tài khoản đăng nhập và vai trò của nhân viên."),
    ("action-logs", "Nhật ký thao tác", "Hệ thống", "LuScrollText", ADMIN, False,
     "Ai đã làm gì, lúc nào — phục vụ kiểm tra và truy vết."),
    ("settings", "Cài đặt công ty", "Hệ thống", "LuSettings", ADMIN, False,
     "Thông tin công ty, quy định tạm ứng, phê duyệt tài khoản."),
    ("account", "Hồ sơ của tôi", "Cá nhân", "LuCircleUser", [], True,
     "Thông tin cá nhân và đổi mật khẩu."),
]
