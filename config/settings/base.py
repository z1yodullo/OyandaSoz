"""
Базовые настройки проекта OYANDASOZ.

Все секреты и параметры окружения читаются из переменных окружения / файла .env
через django-environ. Отдельные окружения (dev / prod / test) лишь переопределяют
несколько значений, см. соседние модули.
"""

from pathlib import Path

from datetime import timedelta
from urllib.parse import urlsplit

import environ
from csp.constants import NONCE, NONE, SELF
from django.utils.translation import gettext_lazy as _

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CSRF_TRUSTED_ORIGINS=(list, []),
    SERVE_MEDIA=(bool, True),
)
# .env необязателен: в Docker переменные приходят из docker-compose.
if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env", overwrite=False)

# --- Базовое -----------------------------------------------------------------
SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")
SITE_ID = 1
SITE_NAME = env("SITE_NAME", default="OYANDASOZ")
# Адрес сайта для ссылок в письмах (без «/» в конце), например https://oyandasoz.tj
SITE_URL = env("SITE_URL", default="http://localhost:8000").rstrip("/")

INSTALLED_APPS = [
    # daphne первым — тогда runserver работает через ASGI (нужно для WebSocket)
    "daphne",
    # оформление Django admin (запасной инструмент суперадмина) — до django.contrib.admin
    "unfold",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "django.contrib.humanize",
    "django.contrib.postgres",
    # сторонние
    "channels",
    "django_celery_beat",
    "django_htmx",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "allauth.mfa",  # двухфакторная аутентификация (TOTP + резервные коды)
    "axes",  # защита от подбора пароля
    "csp",  # Content-Security-Policy
    "django_ratelimit",
    # проект
    "apps.core",
    "apps.accounts",
    "apps.notifications",
    "apps.catalog",
    "apps.listings",
    "apps.procurement",
    "apps.orders",
    "apps.chat",
    "apps.audit",
    "apps.panel",
    "apps.ratings",
    "apps.calculators",
    "apps.finance",
    "apps.claims",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "csp.middleware.CSPMiddleware",
    # мягче CSP только для Django admin (unfold) — строго ПОСЛЕ CSPMiddleware
    "apps.core.security.AdminCSPMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # текущий запрос для журнала действий (IP, браузер)
    "apps.audit.services.AuditRequestMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    # сотрудники: доступ по IP, выход по бездействию, обязательная 2FA
    "apps.core.security.StaffSecurityMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    # не пускает пользователя дальше, пока он не выбрал роль (актуально после входа через Google)
    "apps.accounts.middleware.RoleRequiredMiddleware",
    # превышен лимит запросов → страница 429
    "django_ratelimit.middleware.RatelimitMiddleware",
    # django-axes — последним (страница блокировки после подбора пароля)
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.i18n",
                "apps.core.context_processors.site",
                "apps.notifications.context_processors.unread_notifications",
                "apps.chat.context_processors.chat_unread",
                "apps.panel.context_processors.panel",
            ],
            # иконки и бейджи интерфейса ({% ui_icon %}, {% level_badge %}) — без {% load %}
            "builtins": ["apps.core.templatetags.icons"],
        },
    },
]

WSGI_APPLICATION = None
ASGI_APPLICATION = "config.asgi.application"

# --- База данных ---------------------------------------------------------------
DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Пользователи и аутентификация ---------------------------------------------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    # django-axes первым: заблокированный по подбору пароля не пройдёт ни один способ входа
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    # сотрудникам — не меньше 12 символов
    {
        "NAME": "apps.core.security.StaffMinimumLengthValidator",
        "OPTIONS": {"min_length": env.int("STAFF_PASSWORD_MIN_LENGTH", default=12)},
    },
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "accounts:profile"
LOGOUT_REDIRECT_URL = "core:home"

# django-allauth: вход по email, подтверждение email обязательно, без username
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_CONFIRM_EMAIL_ON_GET = True
# Подтверждение email — КОДОМ из письма (6 цифр, 15 минут, 3 попытки), а не ссылкой:
# после регистрации сразу открывается страница «Введите код»; «Отправить новый код» — там же.
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = True
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_MAX_ATTEMPTS = 3
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_TIMEOUT = 15 * 60
ALLAUTH_USER_CODE_FORMAT = {"numeric": True, "length": 6, "dashed": False}
# «Отправить новый код» — до 3 раз (не чаще раза в 10 с), «Указать другой email» при опечатке — до 2 раз
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_RESEND = 3
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE = 2
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_LOGOUT_ON_GET = False
ACCOUNT_SIGNUP_FORM_CLASS = "apps.accounts.forms.SignupExtraForm"
# вход: понятное сообщение «код уже отправлен» вместо «слишком много попыток» сразу после регистрации
ACCOUNT_FORMS = {"login": "apps.accounts.forms.LoginForm"}
ACCOUNT_ADAPTER = "apps.accounts.adapters.AccountAdapter"
ACCOUNT_EMAIL_SUBJECT_PREFIX = f"[{SITE_NAME}] "
ACCOUNT_DEFAULT_HTTP_PROTOCOL = env("ACCOUNT_DEFAULT_HTTP_PROTOCOL", default="http")

# Частота запросов allauth (дополняет встроенные: вход 30/мин с IP, неудачный вход 5 за 5 мин на логин)
ACCOUNT_RATE_LIMITS = {"signup": "20/h/ip"}

# --- Безопасность: 2FA, подбор пароля, сессии, доступ ----------------------------------------
# 2FA (allauth.mfa): приложение-аутентификатор + резервные коды. Для сотрудников — обязательна.
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes"]
MFA_TOTP_ISSUER = SITE_NAME
MFA_RECOVERY_CODE_COUNT = 10
STAFF_MFA_REQUIRED = env.bool("STAFF_MFA_REQUIRED", default=True)

# django-axes: 5 неудачных попыток для пары «логин + IP» → блокировка на 30 минут
AXES_FAILURE_LIMIT = env.int("AXES_FAILURE_LIMIT", default=5)
AXES_COOLOFF_TIME = timedelta(minutes=env.int("AXES_COOLOFF_MINUTES", default=30))
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_CLIENT_IP_CALLABLE = "apps.core.net.get_client_ip"
AXES_USERNAME_CALLABLE = "apps.core.net.axes_username"
AXES_LOCKOUT_TEMPLATE = "security/lockout.html"
AXES_ENABLE_ACCESS_FAILURE_LOG = True

# Сколько наших прокси (nginx) стоит перед Django — для X-Forwarded-For. 0 — заголовку не верим.
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)
# Доступ к /panel/ и админке только с этих IP/подсетей (через запятую). Пусто — с любых.
PANEL_ALLOWED_IPS = env.list("PANEL_ALLOWED_IPS", default=[])

# Django admin — запасной инструмент суперадмина на неочевидном адресе
ADMIN_URL = env("ADMIN_URL", default="admin/").strip("/") + "/"
# Django admin — только суперадмину: вся работа команды идёт в панели /panel/
ADMIN_SUPERUSER_ONLY = env.bool("ADMIN_SUPERUSER_ONLY", default=True)

# Сессии: сотрудника выкидывает после бездействия (секунды); cookie недоступны скриптам
STAFF_IDLE_TIMEOUT = env.int("STAFF_IDLE_TIMEOUT", default=30 * 60)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = True  # токен берётся из страницы (hx-headers, data-csrf), не из cookie
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"

# Content-Security-Policy (django-csp). Inline-скрипты — только с nonce: {{ request.csp_nonce }}.
_site = urlsplit(SITE_URL)
_ws_origin = f"{'wss' if _site.scheme == 'https' else 'ws'}://{_site.netloc}"
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": [SELF],
        "script-src": [SELF, NONCE],
        "style-src": [SELF, "https://fonts.googleapis.com"],  # шрифты Manrope/Inter (Google Fonts)
        "img-src": [SELF, "data:", "blob:"],
        "font-src": [SELF, "https://fonts.gstatic.com"],
        "connect-src": [SELF, _ws_origin],
        "frame-ancestors": [NONE],
        "form-action": [SELF, "https://accounts.google.com"],
        "base-uri": [SELF],
        "object-src": [NONE],
    }
}

# Ограничение частоты запросов (django-ratelimit, кэш Redis). Ключ — пользователь, иначе IP.
RATELIMIT_IP_META_KEY = "apps.core.net.get_client_ip"
RATELIMIT_VIEW = "apps.core.security.ratelimited_view"
RATE_LIMITS = {
    "form": "20/h",  # заявки, заказы, предложения, выбор роли, предложения в справочник
    "upload": "30/h",  # документы верификации, карточки товаров с фото
    "chat": "30/m",
    "theme": "30/m",
    "documents": "120/h",
}

# Вход через Google: Google сам подтверждает email, поэтому повторно не проверяем
SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_VERIFICATION = "none"
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_LOGIN_ON_GET = False
SOCIALACCOUNT_STORE_TOKENS = False

GOOGLE_CLIENT_ID = env("GOOGLE_CLIENT_ID", default="")
GOOGLE_CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET", default="")
SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {"access_type": "online", "prompt": "select_account"},
        "APPS": (
            [{"client_id": GOOGLE_CLIENT_ID, "secret": GOOGLE_CLIENT_SECRET, "key": ""}]
            if GOOGLE_CLIENT_ID
            else []
        ),
    }
}

# --- Локализация -----------------------------------------------------------------
# Исходные строки интерфейса пишем на русском. Таджикский добавим позже:
# раскомментировать ("tg", ...) и создать переводы в locale/tg.
LANGUAGE_CODE = "ru"
LANGUAGES = [
    ("ru", _("Русский")),
    # ("tg", _("Тоҷикӣ")),
]
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_I18N = True
TIME_ZONE = "Asia/Dushanbe"
USE_TZ = True

# --- Статика и медиа -------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# Публичные файлы (фото товаров)
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("MEDIA_ROOT", default=str(BASE_DIR / "media")))
# В MVP медиа отдаёт сам Django; в продакшене лучше отдать nginx.
SERVE_MEDIA = env("SERVE_MEDIA")

# Приватные файлы (паспорта, документы) — ВНЕ MEDIA_ROOT, без публичного URL.
PRIVATE_MEDIA_ROOT = Path(env("PRIVATE_MEDIA_ROOT", default=str(BASE_DIR / "private_media")))

# Ограничения на загружаемые документы верификации
DOCUMENT_MAX_UPLOAD_MB = env.int("DOCUMENT_MAX_UPLOAD_MB", default=10)
# Ссылка на документ верификации живёт столько секунд (и работает только у того, кому выдана)
PRIVATE_DOC_LINK_TTL = env.int("PRIVATE_DOC_LINK_TTL", default=5 * 60)
# Шифрование документов верификации на диске (apps/core/crypto.py). Пусто — ключ из SECRET_KEY (только разработка).
# ПОТЕРЯ КЛЮЧА = ПОТЕРЯ ДОКУМЕНТОВ: храните его отдельно от резервных копий.
DOCUMENTS_ENCRYPTION_KEY = env("DOCUMENTS_ENCRYPTION_KEY", default="")
DOCUMENTS_ENCRYPTION_OLD_KEYS = env.list("DOCUMENTS_ENCRYPTION_OLD_KEYS", default=[])
DOCUMENT_ALLOWED_EXTENSIONS = ["jpg", "jpeg", "png", "webp", "pdf"]
DATA_UPLOAD_MAX_MEMORY_SIZE = 30 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# --- Почта -----------------------------------------------------------------------
EMAIL_CONFIG = env.email_url("EMAIL_URL", default="consolemail://")
vars().update(EMAIL_CONFIG)
# Копия каждого письма — в Mailpit (http://localhost:8025), даже когда основной сервер — Gmail.
# Пусто или тот же адрес, что EMAIL_URL, — без копии.
EMAIL_MIRROR_URL = env("EMAIL_MIRROR_URL", default="")
if EMAIL_MIRROR_URL and EMAIL_MIRROR_URL != env("EMAIL_URL", default="consolemail://"):
    EMAIL_PRIMARY_BACKEND = EMAIL_CONFIG["EMAIL_BACKEND"]
    EMAIL_MIRROR_CONFIG = env.email_url_config(EMAIL_MIRROR_URL)
    EMAIL_BACKEND = "apps.core.mail.MirrorEmailBackend"
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="OYANDASOZ <noreply@oyandasoz.tj>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# --- Redis, Channels, Celery -------------------------------------------------------
REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")

# Общий кэш — лимиты запросов (allauth, django-ratelimit) должны быть общими для всех процессов
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": env("CACHE_URL", default=REDIS_URL),
        "KEY_PREFIX": "oyandasoz",
    }
}
# встроенный RedisCache Django умеет атомарный incr — предупреждение django-ratelimit лишнее
SILENCED_SYSTEM_CHECKS = ["django_ratelimit.W001"]

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL]},
    }
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=REDIS_URL)
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_TIME_LIMIT = 5 * 60
CELERY_RESULT_EXPIRES = 60 * 60 * 24
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"
# Задача в тестах выполняется сразу, в рабочем окружении — в воркере
CELERY_TASK_ALWAYS_EAGER = env.bool("CELERY_TASK_ALWAYS_EAGER", default=False)
CELERY_TASK_EAGER_PROPAGATES = True
# логи воркера идут через LOGGING Django (иначе Celery заменит корневой логгер и оповещения пропадут)
CELERY_WORKER_HIJACK_ROOT_LOGGER = False

# Оповещения о сбоях суперадминам (apps/core/alerts.py): на сайте + письмом; дубли — не чаще раза в 15 мин
ERROR_ALERTS_ENABLED = env.bool("ERROR_ALERTS_ENABLED", default=True)
ERROR_ALERT_DEDUP_SECONDS = env.int("ERROR_ALERT_DEDUP_SECONDS", default=15 * 60)
# дополнительные адреса для писем о сбоях (через запятую), кроме суперадминов
ERROR_ALERT_EMAILS = env.list("ERROR_ALERT_EMAILS", default=[])
# нет сигнала жизни Celery дольше — плашка на главной панели у суперадмина
HEARTBEAT_STALE_SECONDS = env.int("HEARTBEAT_STALE_SECONDS", default=15 * 60)

# --- Бизнес-константы ------------------------------------------------------------
# Правило актуальности цен (дни без подтверждения)
LISTING_STALE_AFTER_DAYS = 5
LISTING_HIDE_AFTER_DAYS = 7

# Онлайн-проверка документов (см. apps/accounts/verification.py).
# Пусто — ручная проверка админом по чек-листу (госсервисов пока нет).
VERIFICATION_PROVIDER = env("VERIFICATION_PROVIDER", default="")

# Картинки-примеры для справочника (см. apps/catalog/imagegen.py).
# openverse — бесплатные фото со свободной лицензией (без ключа); openai — ИИ (нужен ключ); пусто — заглушки.
IMAGE_PROVIDER = env("IMAGE_PROVIDER", default="openverse")
IMAGE_API_KEY = env("IMAGE_API_KEY", default="")
IMAGE_MODEL = env("IMAGE_MODEL", default="gpt-image-1")
IMAGE_SIZE = env("IMAGE_SIZE", default="1024x1024")
IMAGE_QUALITY = env("IMAGE_QUALITY", default="medium")
IMAGE_MONTHLY_LIMIT = env.int("IMAGE_MONTHLY_LIMIT", default=200)

# --- Логирование -----------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "{asctime} {levelname} {name}: {message}", "style": "{"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simple"},
        # ошибки (500, logger.exception) → оповещение суперадминам
        "staff_alerts": {"class": "apps.core.alerts.StaffAlertHandler", "level": "ERROR"},
    },
    "root": {"handlers": ["console", "staff_alerts"], "level": env("LOG_LEVEL", default="INFO")},
    "loggers": {"django.db.backends": {"level": "WARNING"}},
}

# --- Django admin в оформлении django-unfold (цвета и логотипы бренда) -----------------------------


def _static(path):
    from django.templatetags.static import static

    return lambda request: static(path)


UNFOLD = {
    "SITE_TITLE": f"{SITE_NAME} — админка",
    "SITE_HEADER": SITE_NAME,
    "SITE_SUBHEADER": _("технический инструмент суперадмина"),
    "SITE_URL": "/",
    "SITE_LOGO": {
        "light": _static("img/logo/web/oyandasoz-logo-horizontal.png"),
        "dark": _static("img/logo/web/oyandasoz-logo-horizontal-dark.png"),
    },
    "SITE_ICON": _static("img/logo/web/oyandasoz-icon.png"),
    "SITE_FAVICONS": [
        {"rel": "icon", "sizes": "32x32", "type": "image/png", "href": _static("img/icons/favicon-32.png")},
        {"rel": "apple-touch-icon", "sizes": "180x180", "href": _static("img/icons/apple-touch-icon.png")},
    ],
    "SHOW_VIEW_ON_SITE": True,
    "ENVIRONMENT": "apps.core.security.admin_environment",
    "COLORS": {
        # нейтральные — slate (как на сайте)
        "base": {
            "50": "#f8fafc", "100": "#f1f5f9", "200": "#e2e8f0", "300": "#cbd5e1", "400": "#94a3b8",
            "500": "#64748b", "600": "#475569", "700": "#334155", "800": "#1e293b", "900": "#0f172a",
            "950": "#020617",
        },
        # фирменный синий brand-* (600 = #1F5FD6, 400 = #4F8BFF)
        "primary": {
            "50": "#eef3fc", "100": "#dbe6fa", "200": "#b8cef5", "300": "#8bb0ff", "400": "#4f8bff",
            "500": "#3374e6", "600": "#1f5fd6", "700": "#1a4fb3", "800": "#163f8c", "900": "#12336f",
            "950": "#0b2150",
        },
    },
}
