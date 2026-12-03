"""
Шифрование документов верификации (паспорта, селфи, свидетельства) на диске — Fernet (AES-128-CBC + HMAC).

Ключ — `DOCUMENTS_ENCRYPTION_KEY` (.env, 32 байта в urlsafe-base64: `python manage.py encrypt_documents --new-key`).
Старые ключи для перехода — `DOCUMENTS_ENCRYPTION_OLD_KEYS` (через запятую): ими только расшифровываем.
Если ключа нет — он выводится из SECRET_KEY (удобно в разработке; в продакшне `check --deploy` предупредит:
смена SECRET_KEY сделала бы документы нечитаемыми).

!!! ПОТЕРЯ КЛЮЧА = ПОТЕРЯ ВСЕХ ДОКУМЕНТОВ. Храните ключ отдельно от резервных копий файлов.
"""

import base64
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings

MAGIC = b"OYAENC1\n"  # признак зашифрованного файла (старые файлы — без него, читаются как есть)


def _derived_key() -> bytes:
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"oyandasoz-documents").derive(
        settings.SECRET_KEY.encode()
    )
    return base64.urlsafe_b64encode(raw)


@lru_cache(maxsize=4)
def _fernet(primary: str, old: tuple) -> MultiFernet:
    keys = [primary.encode() if primary else _derived_key()] + [k.encode() for k in old if k]
    return MultiFernet([Fernet(k) for k in keys])


def fernet() -> MultiFernet:
    return _fernet(settings.DOCUMENTS_ENCRYPTION_KEY, tuple(settings.DOCUMENTS_ENCRYPTION_OLD_KEYS))


def is_encrypted(data: bytes) -> bool:
    return data.startswith(MAGIC)


def encrypt(data: bytes) -> bytes:
    return MAGIC + fernet().encrypt(data)


def decrypt(data: bytes) -> bytes:
    """Расшифровка; незашифрованные (старые) файлы возвращаются как есть."""
    if not is_encrypted(data):
        return data
    try:
        return fernet().decrypt(data[len(MAGIC):])
    except InvalidToken as exc:
        raise ValueError("Не удалось расшифровать документ: неверный ключ DOCUMENTS_ENCRYPTION_KEY") from exc


def generate_key() -> str:
    return Fernet.generate_key().decode()
