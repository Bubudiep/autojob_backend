"""Biến giao diện của từng công ty (NewFrontend đọc qua /api/workspace/ và áp vào CSS variables).

Lưu ở Company.theme (JSON). Khoá thiếu → lấy mặc định; màu chính thiếu → Company.primary_color.
"""

import re

from rest_framework import serializers

HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

THEME_DEFAULTS = {
    "primary": "#0c66e4",   # màu chính: nút, mục đang chọn, link
    "sidebar": "light",     # light | dark | brand
    "radius": "default",    # sharp | default | round
    "font": "be-vietnam-pro",  # be-vietnam-pro | inter | system
    "density": "compact",   # compact | comfortable
    "page_bg": "#f7f8f9",   # nền vùng nội dung
    "style": "classic",     # classic | glass — glass chỉ khi gói có tính năng liquid_glass
}

THEME_CHOICES = {
    "sidebar": ("light", "dark", "brand"),
    "radius": ("sharp", "default", "round"),
    "font": ("be-vietnam-pro", "inter", "system"),
    "density": ("compact", "comfortable"),
    "style": ("classic", "glass"),
}
COLOR_KEYS = ("primary", "page_bg")


def validate_theme(value):
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise serializers.ValidationError("Theme phải là object.")
    clean, errors = {}, {}
    for k, v in value.items():
        if k not in THEME_DEFAULTS:
            errors[k] = "Không hỗ trợ."
        elif v in (None, ""):
            continue  # bỏ trống = dùng mặc định
        elif k in COLOR_KEYS:
            if not isinstance(v, str) or not HEX.match(v):
                errors[k] = "Màu dạng #RRGGBB."
            else:
                clean[k] = v.lower()
        elif v not in THEME_CHOICES[k]:
            errors[k] = f"Chọn một trong: {', '.join(THEME_CHOICES[k])}."
        else:
            clean[k] = v
    if errors:
        raise serializers.ValidationError(errors)
    return clean


def effective_theme(company) -> dict:
    """Theme công ty đang dùng. Kiểu giao diện: gói có Liquid Glass thì mặc định glass (quản trị có thể chọn lại
    classic); gói không có hoặc đã hết hạn thì luôn classic, dù theme đã lưu là glass."""
    from .features import has_feature

    theme = dict(THEME_DEFAULTS)
    if company.primary_color and HEX.match(company.primary_color):
        theme["primary"] = company.primary_color.lower()
    theme.update({k: v for k, v in (company.theme or {}).items() if k in THEME_DEFAULTS and v})
    if not has_feature(company, "liquid_glass"):
        theme["style"] = "classic"
    elif not (company.theme or {}).get("style"):
        theme["style"] = "glass"
    return theme
