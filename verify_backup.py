#!/usr/bin/env python3
"""Проверка бэкапа PostgreSQL восстановлением в песочнице.

Берет самый свежий зашифрованный дамп, расшифровывает, поднимает пустой контейнер PostgreSQL
без сети, восстанавливает, выполняет контрольные запросы, шлет отчет в Telegram и удаляет контейнер.
Коды выхода: 0 - прошло, 1 - проверка провалена, 2 - проверку не удалось выполнить.
Запускать на отдельном сервере, не на боевом.
"""
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

SUFFIX = ".dump.enc"
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")


class CheckError(Exception):
    """Проверка не может быть выполнена."""


def load_env(path):
    """Читает KEY=VALUE из файла; переменные окружения имеют приоритет."""
    cfg = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                cfg[key.strip()] = value.strip().strip('"').strip("'")
    cfg.update(os.environ)
    return cfg


def parse_checks(cfg):
    tables = [t.strip() for t in cfg.get("REQUIRED_TABLES", "").split(",") if t.strip()]
    fresh_table, fresh_column = cfg.get("FRESH_TABLE", ""), cfg.get("FRESH_COLUMN", "")
    if not tables or not fresh_table or not fresh_column:
        raise CheckError("задайте REQUIRED_TABLES, FRESH_TABLE и FRESH_COLUMN")
    for name in tables + [fresh_table, fresh_column]:
        if not IDENT.match(name):
            raise CheckError(f"недопустимое имя таблицы или поля: {name}")
    return tables, fresh_table, fresh_column, int(cfg.get("MIN_ROWS", "1")), float(cfg.get("MAX_AGE_HOURS", "26"))


def latest_name(names):
    """Имена вида shop_2026-12-16_0300.dump.enc: самое позднее - последнее по алфавиту."""
    found = sorted(n for n in names if n.endswith(SUFFIX))
    if not found:
        raise CheckError(f"в хранилище нет файлов {SUFFIX}")
    return found[-1]


def run(args, env=None, timeout=1800):
    try:
        done = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout)
    except FileNotFoundError:
        raise CheckError(f"не найдена программа: {args[0]}")
    except subprocess.TimeoutExpired:
        raise CheckError(f"превышено время ожидания: {args[0]}")
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def must(runner, args, what, **kw):
    code, out, err = runner(args, **kw)
    if code != 0:
        raise CheckError(f"{what}: {(err or out)[-300:]}")
    return out


def fetch(cfg, work, runner):
    """BACKUP_SOURCE - локальная папка или удаленный путь rclone вида имя:корзина/папка."""
    source = cfg.get("BACKUP_SOURCE", "")
    if not source:
        raise CheckError("не задан BACKUP_SOURCE")
    if Path(source).is_dir():
        name = latest_name(p.name for p in Path(source).iterdir())
        shutil.copy2(Path(source) / name, work / name)
    else:
        name = latest_name(must(runner, ["rclone", "lsf", "--files-only", source], "список файлов").splitlines())
        must(runner, ["rclone", "copyto", f"{source.rstrip('/')}/{name}", str(work / name)], "скачивание")
    return work / name


def decrypt(cfg, encrypted, runner):
    if not cfg.get("BACKUP_PASS"):
        raise CheckError("не задан BACKUP_PASS")
    plain = encrypted.with_name(encrypted.name[: -len(".enc")])
    env = dict(os.environ, BACKUP_PASS=cfg["BACKUP_PASS"])
    must(runner, ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-pass", "env:BACKUP_PASS",
                  "-in", str(encrypted), "-out", str(plain)], "расшифровка", env=env)
    return plain


def sandbox_args(cfg, name, password):
    return ["docker", "run", "-d", "--name", name, "--network", "none",
            "--memory", cfg.get("SANDBOX_MEMORY", "1g"), "--cpus", cfg.get("SANDBOX_CPUS", "1"),
            "-e", f"POSTGRES_PASSWORD={password}", cfg.get("PG_IMAGE", "postgres:16")]


def query(runner, name, sql):
    return must(runner, ["docker", "exec", name, "psql", "-U", "postgres", "-d", "verify", "-tAX", "-v", "ON_ERROR_STOP=1", "-c", sql],
                "контрольный запрос")


def restore_and_check(cfg, dump, runner, sleep=time.sleep):
    """Возвращает список (название проверки, пройдена ли, подробность)."""
    tables, fresh_table, fresh_column, min_rows, max_age = parse_checks(cfg)
    name = f"verify_sandbox_{secrets.token_hex(4)}"
    must(runner, sandbox_args(cfg, name, secrets.token_urlsafe(18)), "запуск контейнера")
    try:
        for _ in range(60):
            # -h 127.0.0.1: временный сервер первичной инициализации по TCP не отвечает
            if runner(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"])[0] == 0:
                break
            sleep(2)
        else:
            raise CheckError("PostgreSQL в песочнице не поднялся")
        must(runner, ["docker", "cp", str(dump), f"{name}:/tmp/backup.dump"], "копирование дампа")
        must(runner, ["docker", "exec", name, "createdb", "-U", "postgres", "verify"], "создание базы")
        code, _, err = runner(["docker", "exec", name, "pg_restore", "-U", "postgres", "-d", "verify",
                               "--no-owner", "--no-privileges", "--exit-on-error", "/tmp/backup.dump"])
        results = [("восстановление дампа", code == 0, "" if code == 0 else err[-300:])]
        if code != 0:
            return results
        missing = [t for t in tables if query(runner, name, f"SELECT to_regclass('{t}') IS NOT NULL;") != "t"]
        results.append(("таблицы на месте", not missing, "нет: " + ", ".join(missing) if missing else ", ".join(tables)))
        for table in tables:
            if table not in missing:
                rows = int(query(runner, name, f"SELECT count(*) FROM {table};"))
                results.append((f"строк в {table}", rows >= min_rows, str(rows)))
        if fresh_table in missing:
            return results
        age = query(runner, name, f"SELECT EXTRACT(EPOCH FROM (now() - max({fresh_column}))) / 3600 FROM {fresh_table};")
        ok = age != "" and float(age) <= max_age
        results.append(("свежесть последней записи", ok, "записей нет" if age == "" else f"{float(age):.1f} ч назад"))
        return results
    finally:
        runner(["docker", "rm", "-f", "-v", name])


def report(ok, results, seconds, file_name, error=""):
    head = "Бэкап ПРОШЕЛ проверку" if ok else "ПРОВАЛ проверки бэкапа"
    lines = [head, f"файл: {file_name or 'не получен'}", f"время восстановления: {int(seconds) // 60} мин {int(seconds) % 60} с"]
    lines += [f"{'да ' if passed else 'НЕТ'} | {title}: {detail}".rstrip(": ") for title, passed, detail in results]
    if error:
        lines.append(f"ошибка: {error}")
    return "\n".join(lines)


def notify(cfg, text):
    token, chat = cfg.get("TELEGRAM_BOT_TOKEN"), cfg.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram не настроен, отчет только в консоли")
        return False
    data = urllib.parse.urlencode({"chat_id": chat, "text": text[:4000]}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=30).close()
        return True
    except OSError as exc:
        print(f"Telegram: сообщение не отправлено ({type(exc).__name__})")
        return False


def verify(cfg, runner=run, sleep=time.sleep):
    started, file_name, results, error = time.monotonic(), "", [], ""
    try:
        parse_checks(cfg)
        with tempfile.TemporaryDirectory(prefix="verify_") as tmp:
            encrypted = fetch(cfg, Path(tmp), runner)
            file_name = encrypted.name
            results = restore_and_check(cfg, decrypt(cfg, encrypted, runner), runner, sleep)
        code = 0 if all(passed for _, passed, _ in results) else 1
    except Exception as exc:  # любой сбой обязан дойти до отчета
        error, code = str(exc) or type(exc).__name__, 2
    return code, report(code == 0, results, time.monotonic() - started, file_name, error)


if __name__ == "__main__":
    config = load_env(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name(".env"))
    exit_code, text = verify(config)
    print(text)
    notify(config, text)
    sys.exit(exit_code)
