from django.contrib.auth.backends import ModelBackend

from .models import User, make_login_id


class CompanyBackend(ModelBackend):
    """Đăng nhập theo (mã công ty, username, mật khẩu).

    - Có `company` → tìm "<company>:<username>".
    - Không có `company` → username dạng "<company>:<username>" hoặc quản trị nền tảng.
    """

    def authenticate(self, request, username=None, password=None, company=None, **kwargs):
        if username is None:
            username = kwargs.get(User.USERNAME_FIELD)
        if not username or password is None:
            return None
        username = username.strip()
        login_id = make_login_id(company.strip().lower(), username) if company else username.lower()
        user = User._default_manager.select_related("company").filter(login_id=login_id).first()
        if user is None:
            User().set_password(password)  # chống dò user qua thời gian phản hồi
            return None
        if user.company_id and not user.company.is_active:
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
