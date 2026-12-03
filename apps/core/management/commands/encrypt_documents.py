"""
Шифрование документов верификации на диске.

  python manage.py encrypt_documents            — зашифровать файлы, ещё лежащие открыто (повторно безопасно);
  python manage.py encrypt_documents --rekey    — перешифровать всё текущим ключом (после смены ключа:
                                                  старый ключ — в DOCUMENTS_ENCRYPTION_OLD_KEYS);
  python manage.py encrypt_documents --new-key  — показать новый случайный ключ для DOCUMENTS_ENCRYPTION_KEY.
"""

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand

from apps.accounts.models import VerificationDocument
from apps.core import crypto


class Command(BaseCommand):
    help = "Шифрует документы верификации на диске (идемпотентно)."

    def add_arguments(self, parser):
        parser.add_argument("--rekey", action="store_true", help="перешифровать текущим ключом")
        parser.add_argument("--new-key", action="store_true", help="сгенерировать новый ключ и выйти")

    def handle(self, *args, rekey=False, new_key=False, **options):
        if new_key:
            self.stdout.write(crypto.generate_key())
            self.stderr.write("Сохраните ключ в DOCUMENTS_ENCRYPTION_KEY (.env) и отдельно от резервных копий.")
            return
        done = skipped = missing = 0
        for doc in VerificationDocument.objects.all().iterator():
            storage, name = doc.file.storage, doc.file.name
            if not storage.exists(name):
                missing += 1
                continue
            raw = storage.read_raw(name)
            if crypto.is_encrypted(raw) and not rekey:
                skipped += 1
                continue
            plain = crypto.decrypt(raw)
            storage.delete(name)
            storage._save(name, ContentFile(crypto.encrypt(plain)))
            done += 1
        self.stdout.write(f"Зашифровано: {done}, уже были зашифрованы: {skipped}, нет файла: {missing}")
