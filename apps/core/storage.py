"""
Приватное файловое хранилище для документов верификации (паспорта и т.п.).

Файлы лежат в settings.PRIVATE_MEDIA_ROOT, которая НЕ раздаётся веб-сервером.
У хранилища намеренно нет публичного URL: файл можно получить только через
view `accounts:private_document` с проверкой прав.
Файлы на диске ЗАШИФРОВАНЫ (apps/core/crypto.py): при сохранении шифруются, при открытии расшифровываются.
Старые незашифрованные файлы читаются как есть; `manage.py encrypt_documents` шифрует их.
"""

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible
from django.utils.functional import cached_property

from . import crypto


@deconstructible
class PrivateFileSystemStorage(FileSystemStorage):
    @cached_property
    def base_location(self):
        # читаем настройку лениво, чтобы работали override_settings в тестах
        return settings.PRIVATE_MEDIA_ROOT

    @cached_property
    def base_url(self):
        return None

    def _save(self, name, content):
        content.seek(0)
        data = content.read()
        if not crypto.is_encrypted(data):
            data = crypto.encrypt(data)
        return super()._save(name, ContentFile(data))

    def _open(self, name, mode="rb"):
        with super()._open(name, "rb") as fh:
            raw = fh.read()
        result = ContentFile(crypto.decrypt(raw), name=name)
        result.mode = mode
        return result

    def read_raw(self, name) -> bytes:
        """Как файл лежит на диске (для проверки шифрования и команды encrypt_documents)."""
        with super()._open(name, "rb") as fh:
            return fh.read()

    def url(self, name):
        raise ValueError(
            "У приватных файлов нет публичного URL. Используйте view accounts:private_document."
        )


def get_private_storage():
    """Callable для FileField(storage=...) — так хранилище не сериализуется в миграции."""
    return PrivateFileSystemStorage()
