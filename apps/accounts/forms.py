from urllib.parse import parse_qs, urlparse

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from rest_framework.exceptions import Throttled

from .guard import LoginFailureGuard


def plan_expired_message(company) -> str:
    return (
        f"Gói dịch vụ của công ty đã hết hạn ngày {company.plan_expires_at:%d/%m/%Y}. "
        "Vui lòng liên hệ quản trị AutoJob để gia hạn."
    )


class CompanyAuthenticationForm(AuthenticationForm):
    """Đăng nhập app công ty (frontend/): bắt buộc mã công ty."""

    company = forms.CharField(label="Mã công ty", max_length=50)
    error_messages = {**AuthenticationForm.error_messages, "invalid_login": "Sai mã công ty, tên đăng nhập hoặc mật khẩu."}

    def clean(self):
        company = (self.cleaned_data.get("company") or "").strip().lower()
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if company and username and password:
            self.user_cache = authenticate(self.request, username=username, password=password, company=company)
            if self.user_cache is None or self.user_cache.company_id is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)
            company = self.user_cache.company
            if company.plan_expired:
                raise forms.ValidationError(plan_expired_message(company), code="plan_expired")
        return self.cleaned_data


class PlatformAuthenticationForm(AuthenticationForm):
    """Đăng nhập app quản trị nền tảng (admin/): chỉ tài khoản không thuộc công ty."""

    error_messages = {**AuthenticationForm.error_messages, "invalid_login": "Sai tên đăng nhập hoặc mật khẩu, hoặc không phải tài khoản quản trị nền tảng."}

    def clean(self):
        username = (self.cleaned_data.get("username") or "").strip()
        password = self.cleaned_data.get("password")
        if username and password:
            user = None if ":" in username else authenticate(self.request, username=username, password=password)
            if user is None or not user.is_platform_admin:
                raise self.get_invalid_login_error()
            self.user_cache = user
            self.confirm_login_allowed(user)
        return self.cleaned_data


class GuardedLoginMixin:
    """Trang đăng nhập (session) cũng khoá tạm tài khoản khi nhập sai nhiều lần — như API đăng nhập."""

    guard_kind = ""

    def _guard(self):
        company = (self.data.get("company") or "") if self.guard_kind == "company" else ""
        return LoginFailureGuard(self.guard_kind, company, self.data.get("username") or "")

    def clean(self):
        guard = self._guard()
        try:
            guard.check()
        except Throttled as exc:
            raise forms.ValidationError(str(exc.detail), code="locked") from exc
        try:
            data = super().clean()
        except forms.ValidationError as exc:
            if getattr(exc, "code", None) != "plan_expired":
                guard.failed()
            raise
        if getattr(self, "user_cache", None) is not None:
            guard.succeeded()
        return data


class GuardedCompanyAuthenticationForm(GuardedLoginMixin, CompanyAuthenticationForm):
    guard_kind = "company"


class GuardedPlatformAuthenticationForm(GuardedLoginMixin, PlatformAuthenticationForm):
    guard_kind = "platform"


class CompanyLoginView(LoginView):
    """Trang đăng nhập của app công ty. Điền sẵn mã công ty từ `company_hint` trong URL authorize."""

    form_class = GuardedCompanyAuthenticationForm
    template_name = "registration/login.html"

    def get_initial(self):
        initial = super().get_initial()
        nxt = self.request.GET.get("next", "")
        hint = parse_qs(urlparse(nxt).query).get("company_hint", [""])[0] or self.request.GET.get("company", "")
        if hint:
            initial["company"] = hint
        return initial


class PlatformLoginView(LoginView):
    """Trang đăng nhập của app quản trị nền tảng."""

    form_class = GuardedPlatformAuthenticationForm
    template_name = "registration/admin_login.html"
