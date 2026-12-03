import mimetypes
from pathlib import Path

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from apps.audit.models import AuditAction
from apps.audit.services import log_action
from apps.core.security import rate_limit

from . import services
from .documents import resolve_token
from .forms import DealerVerificationForm, ProfileForm, RoleForm, SupplierVerificationForm
from .models import Theme, VerificationDocument
from .permissions import can_view_private_documents


def _safe_next(request, default):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return nxt
    return default


@login_required
@rate_limit("form")
def onboarding_role(request):
    """Выбор роли (нужен после входа через Google, когда роль ещё не задана)."""
    if request.user.role or request.user.is_staff:
        return redirect("accounts:profile")
    form = RoleForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        request.user.role = form.cleaned_data["role"]
        request.user.save(update_fields=["role"])
        messages.success(request, _("Роль сохранена. Добро пожаловать!"))
        return redirect(_safe_next(request, "accounts:profile"))
    return render(request, "accounts/onboarding_role.html", {"form": form})


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Профиль сохранён."))
        return redirect("accounts:profile")
    return render(
        request,
        "accounts/profile.html",
        {"form": form, "role_profile": request.user.profile},
    )


@login_required
@rate_limit("upload")
def verification(request):
    """Страница верификации: статус и (если можно) форма отправки документов."""
    user = request.user
    if user.is_staff:
        return redirect("admin:index")
    role_profile = user.profile
    if role_profile is None:
        return redirect("accounts:onboarding_role")

    form_class = SupplierVerificationForm if user.is_supplier else DealerVerificationForm
    form = None
    if role_profile.can_submit:
        form = form_class(
            request.POST or None, request.FILES or None, instance=role_profile, user=user
        )
        if request.method == "POST" and form.is_valid():
            profile_obj = form.save()
            try:
                services.submit_verification(profile_obj, form.documents())
            except services.VerificationError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request, _("Документы отправлены на проверку. Мы сообщим о результате.")
                )
                return redirect("accounts:verification")

    return render(
        request,
        "accounts/verification.html",
        {"form": form, "role_profile": role_profile},
    )


@login_required
@require_GET
@rate_limit("documents", method="GET")
def private_document(request, token):
    """
    Отдаёт документ верификации из приватного хранилища по временной ссылке (см. documents.py).
    Доступ — только сотрудникам с правом accounts.view_verificationdocument.
    Остальным (и по чужой/просроченной ссылке) отвечаем 404, чтобы не раскрывать существование файла.
    Каждый просмотр — запись в журнале действий.
    """
    if not can_view_private_documents(request.user):
        raise Http404
    pk = resolve_token(token, request.user)
    if pk is None:
        raise Http404
    doc = get_object_or_404(VerificationDocument, pk=pk)
    log_action(
        AuditAction.DOCUMENT_VIEW, obj=doc, owner=doc.user.email, doc_type=doc.get_doc_type_display()
    )
    try:
        fh = doc.file.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    content_type = mimetypes.guess_type(doc.file.name)[0] or "application/octet-stream"
    response = FileResponse(fh, content_type=content_type)
    suffix = Path(doc.file.name).suffix
    response["Content-Disposition"] = f'inline; filename="document-{doc.pk}{suffix}"'
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@require_POST
@login_required
@rate_limit("theme")
def set_theme(request):
    """Сохраняет тему в профиле, чтобы она была одинаковой на всех устройствах (вызывается из theme.js)."""
    theme = request.POST.get("theme", "")
    if theme not in Theme.values:
        return HttpResponseBadRequest("unknown theme")
    if request.user.theme != theme:
        request.user.theme = theme
        request.user.save(update_fields=["theme"])
    return HttpResponse(status=204)


# --- Подтверждение email кодом -----------------------------------------------------------------

from allauth.account.internal.flows.email_verification_by_code import EmailVerificationProcess  # noqa: E402
from allauth.account.internal.stagekit import LOGIN_SESSION_KEY  # noqa: E402
from allauth.account.views import ConfirmEmailVerificationCodeView  # noqa: E402


class ConfirmEmailCodeView(ConfirmEmailVerificationCodeView):
    """
    Страница «Введите код из письма» (allauth) + защита от вечного цикла редиректов
    «/accounts/login/ ↔ /accounts/confirm-email/».

    Цикл возникает, когда в сессии осталась незавершённая стадия входа «подтвердите email», а данных
    о коде нет (например, вход начат, когда подтверждение было ссылкой, или код протух): вход ведёт
    сюда, отсюда — снова на вход. Такую устаревшую стадию очищаем и открываем обычный вход:
    после входа по паролю allauth сам отправит свежий код.
    """

    def dispatch(self, request, *args, **kwargs):
        if (
            request.user.is_anonymous
            and request.session.get(LOGIN_SESSION_KEY)
            and EmailVerificationProcess.resume(request) is None
        ):
            request.session.pop(LOGIN_SESSION_KEY, None)
            messages.info(request, _("Сессия входа устарела. Войдите ещё раз — мы пришлём код подтверждения на почту."))
            return redirect("account_login")
        return super().dispatch(request, *args, **kwargs)


confirm_email_code = ConfirmEmailCodeView.as_view()
