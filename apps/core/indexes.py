"""Index dùng chung cho Postgres."""

from django.contrib.postgres.indexes import GinIndex, OpClass
from django.db.models.functions import Upper


def trigram(name: str, field: str) -> GinIndex:
    """GIN trigram trên UPPER(field): khớp đúng biểu thức `icontains` của Django (UPPER(col) LIKE UPPER('%x%')),
    để ô tìm kiếm (SearchFilter) không phải quét cả bảng khi dữ liệu lớn. Cần extension pg_trgm."""
    return GinIndex(OpClass(Upper(field), name="gin_trgm_ops"), name=name)
