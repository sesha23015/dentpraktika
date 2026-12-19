"""Local bootstrap for individual administrator accounts."""

import getpass
import sys
import warnings

from argon2.exceptions import HashingError
from sqlalchemy.exc import SQLAlchemyError

from dentcourse.access import DuplicateLogin, InvalidAccountInput, create_admin
from dentcourse.db import create_db_engine


def create_admin_command() -> int:
    args = sys.argv[1:]
    if args in (["-h"], ["--help"]):
        print("Использование: create-admin LOGIN")
        return 0
    if len(args) != 1 or args[0].startswith("-"):
        print("Укажите логин: create-admin LOGIN", file=sys.stderr)
        return 2

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Пароль: ")
    except (getpass.GetPassWarning, EOFError, OSError, KeyboardInterrupt):
        print("Для ввода пароля требуется терминал со скрытым вводом.", file=sys.stderr)
        return 1

    try:
        engine = create_db_engine()
        try:
            with engine.begin() as connection:
                create_admin(connection, args[0], password)
        finally:
            engine.dispose()
    except (DuplicateLogin, InvalidAccountInput) as error:
        print(error, file=sys.stderr)
        return 1
    except (HashingError, SQLAlchemyError, RuntimeError, ValueError):
        print(
            "Не удалось создать администратора. Проверьте конфигурацию БД и миграции.",
            file=sys.stderr,
        )
        return 1

    print("Учётная запись администратора создана.")
    return 0
