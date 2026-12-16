# Проверка бэкапа восстановлением (эпизод 77)

Каждую ночь разворачивает свежую копию PostgreSQL в пустом контейнере без сети и сообщает в Telegram, прошла ли проверка. Канал: [@ByteAutomate_AI](https://t.me/ByteAutomate_AI). Внедрение под ключ: @konstantin_100.

## Архитектура
Боевой сервер: `make_backup.sh` (pg_dump, openssl, rclone) → объектное хранилище → сервер проверки: n8n по расписанию → `verify_backup.py` → контейнер PostgreSQL `--network none` → три запроса → Telegram. n8n запускается через Docker Compose, доступ извне по желанию через Cloudflare Tunnel. Без подписки: платите за сервер и хранилище.

## Проба без сервера
```
git clone https://github.com/Kavilucky/ep77-backup-sandbox-verify-3d
cd ep77-backup-sandbox-verify-3d
```
```
python -m unittest test_verify
```

Полный запуск описан в `Инструкция.txt`.

## Честные ограничения
- Это шаблон без боевого прогона: с настоящими Docker, PostgreSQL, rclone, n8n, Telegram и туннелем он не запускался. Проверены только логика скрипта на подставных командах и расшифровка openssl.
- Проверяется только база PostgreSQL, не файлы пользователей.
- Пользователь с правом на Docker фактически имеет права root: сервер проверки отдельный и защищенный.
- Копии по правилу 3-2-1.

VPS: [Timeweb Cloud](https://timeweb.cloud/r/nf413716) (партнёрская ссылка: автор получает вознаграждение).

## Лицензия
MIT.
