# AGENTS.md — django_hw

## О проекте

Django-платформа «ДЗ по информатике» для учителя и учеников: банки задач, курсы и уроки, классы, задания, проверка ответов, программирование в песочнице, статистика, 2FA.

- Production: https://olomar.pythonanywhere.com (free-план PythonAnywhere).
- Репозиторий: https://github.com/010mar/django_hw, ветка `main`.
- Локальная БД — не production. Реальные банки и данные смотреть на PA.

## Стек

- Python 3.13, Django 5.2, SQLite.
- django-allauth: вход по email, Google/Yandex, TOTP + recovery codes.
- WhiteNoise для статики, Markdown + bleach для условий задач.
- Pillow, qrcode, fido2, cryptography, requests.
- Своя песочница `sandbox.runner`: subprocess с лимитами, опционально Docker.

## Быстрый старт (Windows)

```powershell
cd C:\Users\olomar\django_hw
.venv\Scripts\python.exe manage.py migrate
.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Или запустить `start.bat` — он создаст venv при необходимости, применит миграции и откроет браузер.

## Тесты и проверки

```powershell
.venv\Scripts\python.exe manage.py check
.venv\Scripts\python.exe manage.py test
```

Полный прогон тестов занимает около 7 минут. Перед завершением изменений запускать полный набор. Ruff установлен, отдельного конфига в проекте нет.

## Структура

- `config/` — settings, корневые URL, WSGI/ASGI, защищённая отдача media.
- `accounts/` — кастомный `User` с ролями, `ParentLink`, профиль, allauth.
- `tasks/` — банки, темы, задачи, картинки/файлы, курсы, модули, уроки, экзамен.
- `assignments/` — классы, инвайты, задания, решения, проверка, журнал.
- `sandbox/` — запуск кода и проверка тестов.
- `stats/` — агрегаты по `Submission` (без собственных моделей).
- `templates/` — общие и приложенческие шаблоны.
- `scripts/` — деплой, бэкап, API-хелпер для PythonAnywhere.

## Ключевые модели

- `User` (`role`: teacher/student/parent), `ParentLink`.
- `TaskBank` → `Topic` → `Task`.
- `TaskImage`, `TaskAttachment`, `TaskBlock` (пропуски), `AnswerOption`, `TestCase`.
- `Course` → `CourseModule` → `Lesson` → `LessonTask` → `Task`.
- `ClassGroup` (учитель, студенты, инвайт) → `Assignment` → `Submission`.
- `Submission` — единая точка правды по ответам, попыткам, статусам и баллам. Статистика и журнал строятся по ней.
- Обычное задание идёт через `Assignment`; экзамен — через `Lesson` (`Submission.assignment` может быть пустым).

## Правила работы

- Отвечать пользователю по-русски, кратко и по делу.
- Не удалять пользовательские данные без подтверждения.
- Не коммитить секреты: `.env`, `.pa_api_token`, `db.sqlite3`, `media/`, `staticfiles/`.
- После завершения задачи: прогнать тесты, закоммитить и запушить изменения (по договорённости пользователя).
- Не полагаться на локальную БД как на production: там тестовые данные.
- Медиа отдаётся только через `config/media.py`; не открывать `media/` напрямую.
- Следить за диском PA: free-план 512 МБ, свободное место проверять через `du -sh /home/olomar`.
- Не добавлять большие файлы в медиа без необходимости; крупные .txt сжимать в .zip.
- UI и новые тексты — на русском.
- Соблюдать существующий стиль: функциональные Django-представления, шаблоны в `templates/`, минимум лишних комментариев.

## Деплой на PythonAnywhere

```powershell
.venv\Scripts\python.exe scripts\pa.py deploy
```

Токен PA лежит в `C:\Users\olomar\.pa_api_token` и не коммитится. Если API отвечает 412 — попросить пользователя открыть PA Consoles → Bash и оставить консоль открытой.

Бэкап БД на PA:

```bash
cd /home/olomar/django_hw
bash scripts/backup_pa.sh
```

На free-плане scheduled tasks недоступны, поэтому бэкапы и чистка — вручную.

## Импорт задач

```powershell
.venv\Scripts\python.exe manage.py import_tasks --file export.json --media-dir . --bank "Название" --author <username> --append --consume-media
```

Поддерживаются `--replace`, `--append`, `--consume-media`, `--skip-unanswered`, `--numbers`, `--limit`, `--dry-run`. Медиа: изображения и вложения копируются в `media/tasks/...`.

## Полезные команды

```powershell
# миграции
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe manage.py migrate

# проверка
.venv\Scripts\python.exe manage.py check

# тесты конкретного приложения
.venv\Scripts\python.exe manage.py test tasks

# запуск на PA-консоли
.venv\Scripts\python.exe scripts\pa.py run "du -sh /home/olomar"
```

## Переменные окружения

В production задаются через `.env` или окружение PA: `DJANGO_DEBUG=False`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, SMTP-параметры. Значения не хранить в репозитории.

## Безопасность

- Зависимости зафиксированы в `requirements.txt` точными версиями; обновлять осознанно и проверять через OSV/pip-audit.
- Песочница задач на программирование по умолчанию отключена (fail-closed): на PA нет Docker, а `SubprocessRunner` не изолирует ФС и сеть. Для локальной разработки можно явно включить `DJANGO_SANDBOX_ALLOW_SUBPROCESS=1`; на production так делать нельзя.
- Админка `/admin/` доступна только staff-пользователю с включённой 2FA (TOTP/WebAuthn в разделе «Безопасность») после свежего входа через сайт с подтверждением 2FA. Парольный вход в админку отключён — он перенаправляет на обычную страницу входа.
- Раздача media нормализует путь и отклоняет `..`, `.`, пустые сегменты; не ослаблять проверку в `config/media.py`.
- В шаблонах подключения к CDN должны иметь `integrity` (SRI); заголовки CSP и Permissions-Policy задаются в `config/middleware.py`.
