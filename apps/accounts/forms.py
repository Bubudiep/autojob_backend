from urllib.parse import parse_qs, urlparse

from django import forms
from django.contrib.auth import authenticate
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView


def plan_expired_message(company) -> str:
    return (
        f"Gói dịch vụ của công ty đã hết hạn ngày {company.plan_expires_at:%d/%m/%Y}. "
        "Vui lòng liên hệ quản trị AutoJob để gia hạn."
    )


class CompanyAuthenticationForm(AuthenticationForm):
    """Đăng nhập app công ty (frontend/): bắt buộc mã công ty."""

    company = forms.CharField(label="Mã công ty", max_length=50)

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


class CompanyLoginView(LoginView):
    """Trang đăng nhập của app công ty. Điền sẵn mã công ty từ `company_hint` trong URL authorize."""

    form_class = CompanyAuthenticationForm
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

    form_class = PlatformAuthenticationForm
    template_name = "registration/admin_login.html"
