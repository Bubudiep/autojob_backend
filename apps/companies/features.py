"""Tính năng bật theo gói dịch vụ (Plan.features).

Plan.features là danh sách chuỗi. Chuỗi trùng mã bên dưới là tính năng hệ thống mở khoá; chuỗi khác là dòng giới thiệu
tự do hiện ở trang chọn gói. Gói hết hạn thì mọi tính năng đều tắt.
"""

PLAN_FEATURES = {
    "liquid_glass": "Giao diện Liquid Glass",
    "desktop_client": "App máy tính riêng",
}


def company_features(company) -> list[str]:
    """Mã tính năng công ty đang được dùng: theo gói hiện tại, còn hạn."""
    plan = company.plan
    if plan is None or company.plan_expired:
        return []
    return [code for code in PLAN_FEATURES if code in (plan.features or [])]


def has_feature(company, code: str) -> bool:
    return code in company_features(company)


def feature_labels(features) -> list[str]:
    """Hiển thị cho khách: mã → tên tính năng, dòng tự do giữ nguyên."""
    return [PLAN_FEATURES.get(f, f) for f in features or []]
