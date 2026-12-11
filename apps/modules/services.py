from .models import AppModule, CompanyApp


def company_app_rows(company, include_inactive=False):
    """Mọi app trong danh mục + cấu hình của công ty (đã gộp), sắp theo thứ tự hiển thị."""
    catalog = AppModule.objects.all() if include_inactive else AppModule.objects.filter(is_active=True)
    configs = {c.app_id: c for c in CompanyApp.objects.filter(company=company)}
    rows = []
    for app in catalog:
        cfg = configs.get(app.id)
        enabled = True if app.is_core else (cfg.is_enabled if cfg else app.is_default)
        rows.append({
            "app": app,
            "configured": cfg is not None,
            "enabled": enabled,
            "order": cfg.order if cfg and cfg.order is not None else app.order,
            "label": cfg.label if cfg else "",
            "group": cfg.group if cfg else "",
        })
    rows.sort(key=lambda r: (r["order"], r["app"].name))
    return rows


def workspace_apps(company, role):
    """App hiện trên sidebar của 1 user: đang bật cho công ty và vai trò được dùng."""
    out = []
    for r in company_app_rows(company):
        app = r["app"]
        if not r["enabled"] or (app.roles and role not in app.roles):
            continue
        out.append({
            "key": app.key,
            "name": r["label"] or app.name,
            "description": app.description,
            "icon": app.icon,
            "group": r["group"] or app.group,
            "order": r["order"],
        })
    return out
