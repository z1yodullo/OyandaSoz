"""Адаптеры django-allauth."""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.core import context as allauth_context
from django.conf import settings
from django.contrib.sites.shortcuts import get_current_site
from django.urls import reverse
from django.utils.html import strip_tags

from apps.notifications.emails import render_html
from apps.notifications.tasks import send_email_task


class AccountAdapter(DefaultAccountAdapter):
    def send_mail(self, template_prefix, email, context):
        """
        Письма allauth (подтверждение email, сброс пароля) рендерим здесь,
        а отправляем в фоне через Celery — пользователь не ждёт SMTP.
        """
        request = allauth_context.request
        ctx = {"email": email, "current_site": get_current_site(request), "request": request}
        ctx.update(context)
        msg = self.render_mail(template_prefix, email, ctx)

        html = None
        body = msg.body
        if getattr(msg, "content_subtype", "plain") == "html":
            html, body = msg.body, strip_tags(msg.body)
        for content, mimetype in getattr(msg, "alternatives", []):
            if mimetype == "text/html":
                html = content
        if html is None:
            # у allauth письма текстовые — оформляем их в общий шаблон с логотипом
            # (код подтверждения — крупным блоком; в тексте письма он тоже есть)
            subject = msg.subject.removeprefix(settings.ACCOUNT_EMAIL_SUBJECT_PREFIX)
            code = str(ctx.get("code") or "")
            text = body.replace(code, "").rstrip() if code else body
            html = render_html(subject, text, code=code)

        send_email_task.delay(
            subject=msg.subject, body=body, to=list(msg.to), html=html, from_email=msg.from_email
        )

    def respond_user_inactive(self, request, user):
        """
        Заблокированный ввёл верный пароль — allauth ведёт на «Аккаунт неактивен».
        Причину блокировки кладём в сессию, страница account/account_inactive.html её покажет.
        """
        request.session["blocked_reason"] = getattr(user, "blocked_reason", "") or ""
        return super().respond_user_inactive(request, user)

    def get_login_redirect_url(self, request):
        """
        После входа: дилера — в «Мои товары», сотрудника — в панель управления.
        Если пользователь шёл на конкретную страницу (?next=), allauth ведёт туда.
        """
        user = request.user
        if user.is_authenticated and user.is_dealer:
            return reverse("listings:dealer_list")  # главная дилера — «Мои товары»
        if user.is_authenticated and user.is_staff:
            from apps.panel.sections import can_use_panel

            if can_use_panel(user):
                return reverse("panel:dashboard")
        return super().get_login_redirect_url(request)

    def get_signup_redirect_url(self, request):
        # после регистрации ведём в профиль: там подсказка про верификацию
        return reverse("accounts:profile")
