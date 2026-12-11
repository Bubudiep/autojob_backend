from django.db import models


def money(**kwargs):
    """Tiền VND (giữ 2 số lẻ để không mất dữ liệu khi import)."""
    kwargs.setdefault("default", 0)
    return models.DecimalField(max_digits=14, decimal_places=2, **kwargs)


def hours(**kwargs):
    kwargs.setdefault("default", 0)
    return models.DecimalField(max_digits=7, decimal_places=2, **kwargs)


ACTIVE_STATUS = [("active", "Hoạt động"), ("inactive", "Ngừng")]
