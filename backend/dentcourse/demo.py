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

LECTURERS = {
    "alina": "Алина Морозова\nЭндодонтия и микроскопия. Ведёт практикумы по разбору снимков, диагностике и планированию работы на моделях. На занятии даёт каждому участнику обратную связь по чек-листу.\nВымышленный лектор учебного каталога.",
    "maxim": "Максим Орлов\nТерапевтическая и реставрационная стоматология. Преподаёт анатомию жевательных зубов, прямые реставрации и проверку формы на фантомах. Разбирает типовые ошибки по фото работ.\nВымышленный лектор учебного каталога.",
    "daria": "Дарья Волкова\nДентальная фотография и цифровые протоколы. Показывает, как построить воспроизводимую съёмку и документировать результат без персональных данных пациентов.\nВымышленный лектор учебного каталога.",
    "elena": "Елена Орлова\nИзоляция рабочего поля и организация приёма. Ведёт практикумы для врачей и ассистентов, разбирает выбор оснащения, эргономику и взаимодействие в четыре руки.\nВымышленный лектор учебного каталога.",
}

DEMO_COURSES = (
    ("Эндодонтия с нуля", "Ростов-на-Дону", "18900", 2, "alina",
     "День 1. Диагностика, анатомия корневых каналов и выбор инструментов. Разбор снимков и планирование доступа.\nДень 2. Сравнение учебных случаев, документация и типовые ошибки.",
     "Разбор примеров и отработка навыка на учебных материалах. Каждый участник составляет план для двух случаев и получает замечания преподавателя.",
     "Подойдёт ординаторам и начинающим врачам. Нужны базовые знания анатомии зуба. Возьмите халат и блокнот. Модели предоставляются."),
    ("Прямая реставрация жевательных зубов", "Ростов-на-Дону", "24500", 1, "maxim",
     "День 1. Принципы адгезии, композиты и анатомия окклюзионной поверхности.\nДень 2. Последовательность моделирования, проверка контактов и разбор ошибок.",
     "На типодонте участник моделирует бугры и фиссуры, проверяет форму и сравнивает работу с эталоном.",
     "Базовая терапевтическая подготовка и знание анатомии моляров. Халат и защитные очки. Композиты и модели предоставляются."),
    ("Дентальная фотография на старте", None, "0", 19, "daria",
     "Кадрирование, баланс белого и основы фотопротокола. Разбор ракурсов, света и структуры фотоархива.\nВо второй день — сравнение примеров и разбор присланных учебных кадров.",
     "Снимите учебную модель или нейтральный предмет на смартфон. Лектор разберёт свет, резкость и композицию.",
     "Нужны смартфон или камера, устойчивый интернет и возможность отправить учебные снимки. Фотографии пациентов на разбор не принимаются."),
    ("Коффердам: работа в боковом отделе", "Таганрог", "12000", 1, "elena",
     "Выбор клампа, платка и рамки. Работа с учебными моделями.\nСравнение способов изоляции и разбор причин негерметичности.",
     "Пары отрабатывают подбор оснащения и установку на фантоме. Итог — самостоятельный проход по чек-листу.",
     "Базовые знания анатомии. Подойдёт врачу и ассистенту. Халат и очки. Все расходники предоставляются."),
    ("Разбор снимков в эндодонтии", "Новочеркасск", "13900", 11, "alina",
     "Принципы чтения учебных снимков, поиск анатомических ориентиров и формулировка вопросов для диагностики.\nОбсуждение случаев с неоднозначными признаками.",
     "Самостоятельная разметка учебных снимков и групповое сравнение выводов. Итог — шаблон разбора случая.",
     "Подойдёт ординаторам и врачам. Повторите строение корней. Возьмите ноутбук или планшет."),
    ("Анатомия и форма фронтальных реставраций", "Ростов-на-Дону", "21900", 1, "maxim",
     "Пропорции, текстура и работа с учебной шкалой оттенков.\nСравнение формы на фото до и после моделирования.",
     "Моделирование резца на фантоме, фотографирование результата и индивидуальная обратная связь.",
     "Нужны базовые знания композитных материалов, халат и защитные очки. Работа только на учебных моделях."),
    ("Цифровой протокол первого приёма", None, "4900", 14, "daria",
     "Какие учебные кадры и файлы нужны для обсуждения случая. Именование, структура папок и шаблон отчёта.\nТиповые ошибки при передаче файлов между коллегами.",
     "Из предоставленного набора учебных файлов участник собирает последовательный протокол и обсуждает его с группой.",
     "Ноутбук, браузер и интернет. Опыт работы со сканером необязателен. Используйте вымышленные материалы."),
    ("Ассистирование в четыре руки", "Таганрог", "8900", 21, "elena",
     "Расположение участников, подготовка рабочего места и последовательность передачи инструментов.\nРазбор ситуаций, в которых нарушается рабочий ритм.",
     "Работа в парах на фантоме. Смена ролей, тренировочный сценарий приёма и обратная связь по эргономике.",
     "Для начинающих ассистентов и врачей. Возьмите сменную обувь и рабочую форму. Учебное оснащение предоставляется."),
)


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
        pass

    admin = access.sign_in(connection, "demo-admin", password)
    try:
        access.create_organizer(
            connection, admin_token=admin, name="Демо-центр «Практикум»",
            kind="training_center", login="demo-organizer", password=password,
        )
    except access.DuplicateLogin:
        pass
    organizer = access.sign_in(connection, "demo-organizer", password)
    first_day = (datetime.now(ZoneInfo(ZONE)) + timedelta(days=30)).replace(
        hour=10, minute=0, second=0, microsecond=0,
    )
    existing = {item.title: item.status for item in courses.list_courses(connection, organizer)}
    for index, (title, city, price, direction, lecturer, theory, practice, requirements) in enumerate(DEMO_COURSES):
        status = existing.get(title)
        if status and status.publication_state != "published":
            continue
        draft = (courses.get_draft(connection, organizer, course_id=status.course_id)
                 if status else courses.create_course(connection, organizer))
        bio = LECTURERS[lecturer]
        if draft.data.lecturer == bio and draft.data.theory_program == theory:
            continue
        start = draft.data.starts_at or first_day + timedelta(days=7 * index)
        draft = courses.save_draft(
            connection, organizer, course_id=draft.status.course_id,
            expected_revision=draft.status.revision,
            data=CourseData(
                title=title, theory_program=theory, lecturer=bio,
                practice_program=practice, requirements=requirements,
                format="offline" if city else "online", city_id=city_ids.get(city), tzid=ZONE,
                starts_at=start, ends_at=draft.data.ends_at or start + timedelta(days=1, hours=5), price_rub=Decimal(price),
                external_url="https://example.com/", direction_ids=(direction,), level_ids=(1,),
            ),
        )
        courses.publish_course(
            connection, organizer, course_id=draft.status.course_id, expected_revision=draft.status.revision,
        )
    access.sign_out(connection, organizer)
    access.sign_out(connection, admin)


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
