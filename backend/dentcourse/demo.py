"""Prepare fictional courses for a local demonstration."""
import argparse
from datetime import datetime, timedelta
from decimal import Decimal
import os
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select

from dentcourse import access, courses
from dentcourse.course_data import CourseData
from dentcourse.db import create_db_engine
from dentcourse.models import City


ZONE = "Europe/Moscow"
REGION = "Ростовская область"
CITY_NAMES = ("Ростов-на-Дону", "Таганрог", "Новочеркасск")


def add_cities(connection):
    existing = dict(connection.execute(
        select(City.name, City.id).where(City.name.in_(CITY_NAMES), City.region == REGION)
    ).all())
    for name in CITY_NAMES:
        if name not in existing:
            existing[name] = connection.scalar(
                insert(City).values(name=name, region=REGION, tzid=ZONE).returning(City.id)
            )
    return existing


def load_demo(connection, password, city_ids):
    try:
        access.create_admin(connection, "demo-admin", password)
    except access.DuplicateLogin:
        access.sign_in(connection, "demo-admin", password)
        print("Демонстрационные курсы уже добавлены.")
        return

    admin = access.sign_in(connection, "demo-admin", password)
    access.create_organizer(
        connection, admin_token=admin, name="Демо-центр «Практикум»",
        kind="training_center", login="demo-organizer", password=password,
    )
    organizer = access.sign_in(connection, "demo-organizer", password)
    first_day = (datetime.now(ZoneInfo(ZONE)) + timedelta(days=30)).replace(
        hour=10, minute=0, second=0, microsecond=0,
    )
    entries = [
        ("Эндодонтия с нуля", "Ростов-на-Дону", "18900", 2, "Алина Морозова",
         "Диагностика, анатомия корневых каналов и выбор инструментов."),
        ("Прямая реставрация жевательных зубов", "Ростов-на-Дону", "24500", 1, "Максим Орлов",
         "Принципы адгезии, композиты и анатомия окклюзионной поверхности."),
        ("Дентальная фотография на старте", None, "0", 19, "Дарья Волкова",
         "Кадрирование, баланс белого и основы фотопротокола."),
        ("Коффердам: работа в боковом отделе", "Таганрог", "12000", 1, "Елена Орлова",
         "Выбор клампа, платка и рамки. Работа с учебными моделями."),
    ]
    for index, (title, city, price, direction, lecturer, theory) in enumerate(entries):
        draft = courses.create_course(connection, organizer)
        start = first_day + timedelta(days=7 * index)
        draft = courses.save_draft(
            connection, organizer, course_id=draft.status.course_id,
            expected_revision=draft.status.revision,
            data=CourseData(
                title=title, theory_program=theory, lecturer=lecturer,
                practice_program="Разбор примеров и отработка навыка на учебных материалах.",
                requirements="Базовые знания анатомии зуба. Опыт участия в курсах не требуется.",
                format="offline" if city else "online", city_id=city_ids.get(city), tzid=ZONE,
                starts_at=start, ends_at=start + timedelta(days=1, hours=5), price_rub=Decimal(price),
                external_url="https://example.com/", direction_ids=(direction,), level_ids=(1,),
            ),
        )
        courses.publish_course(
            connection, organizer, course_id=draft.status.course_id, expected_revision=draft.status.revision,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cities-only", action="store_true", help="Load reference data without demo accounts")
    args = parser.parse_args()
    password = os.environ.get("DENTCOURSE_DEMO_PASSWORD")
    if not args.cities_only and not password:
        parser.error("set DENTCOURSE_DEMO_PASSWORD for demo accounts")
    engine = create_db_engine()
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("LOCK TABLE cities IN SHARE ROW EXCLUSIVE MODE")
            cities = add_cities(connection)
            if not args.cities_only:
                load_demo(connection, password, cities)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
