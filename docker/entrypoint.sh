#!/bin/sh
# Точка входа контейнеров web / celery_worker / celery_beat.
# Ждёт PostgreSQL; в контейнере web (RUN_MIGRATIONS=1) ещё и готовит базу.
set -e

echo "Ожидание PostgreSQL..."
python - <<'PY'
import os, sys, time
import psycopg
url = os.environ["DATABASE_URL"]
for attempt in range(60):
    try:
        psycopg.connect(url, connect_timeout=3).close()
        sys.exit(0)
    except Exception as exc:  # noqa: BLE001
        print(f"  БД недоступна ({exc.__class__.__name__}), повтор через 1 с")
        time.sleep(1)
print("PostgreSQL так и не стал доступен", file=sys.stderr)
sys.exit(1)
PY

if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
    echo "Миграции и начальные данные..."
    python manage.py migrate --noinput
    # документы верификации на диске — только в зашифрованном виде (повторно безопасно)
    python manage.py encrypt_documents
    python manage.py seed_initial_data
    python manage.py setup_roles
    # --clear: удалённые из static/ файлы не должны продолжать раздаваться из тома staticfiles
    python manage.py collectstatic --noinput --clear --verbosity 0
    # переводы (когда появятся .po-файлы)
    python manage.py compilemessages --ignore=.venv >/dev/null 2>&1 || true
fi

exec "$@"
