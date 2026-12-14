from django.contrib.auth.views import LoginView, PasswordResetView
from django.utils.decorators import method_decorator

from accounts.turnstile import verify_turnstile
from careercoach.security import rate_limited


@method_decorator(rate_limited("login", "LOGIN_ATTEMPTS_PER_MINUTE", 60), name="dispatch")
class ThrottledLoginView(LoginView):
    template_name = "accounts/login.html"

    def form_valid(self, form):
        if not verify_turnstile(self.request):
            form.add_error(None, "Verification check failed. Please try again.")
            return self.form_invalid(form)
        return super().form_valid(form)


@method_decorator(rate_limited("password-reset", "PASSWORD_RESET_PER_HOUR", 3600), name="dispatch")
class ThrottledPasswordResetView(PasswordResetView):
    pass
