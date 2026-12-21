import { el, box, link, field, input, select, choices, button, pill, message, price,
  formatName, formats, externalLink, options, handleForm,
  dateField, dateInputValue, parseDateInput, directionName } from "./ui.js?v=russian";

import { recordGoal } from "./analytics.js?v=local-metrika";

const moscow = "Europe/Moscow";
const dateFormat = new Intl.DateTimeFormat("ru-RU", { dateStyle: "long", timeZone: moscow });
const clockFormat = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit", timeZone: moscow });
const apiQuery = params => { const query = new URLSearchParams(params); query.set("tzid", moscow); return query; };

function courseSchedule({ starts_at, ends_at }) {
  const start = new Date(starts_at);
  const end = new Date(ends_at);
  return {
    dates: dateFormat.formatRange(start, end),
    hours: `${clockFormat.format(start)}–${clockFormat.format(end)} МСК`,
    multipleDays: dateFormat.format(start) !== dateFormat.format(end),
  };
}

const fields = ["search", "direction_ids", "level_ids", "city_id", "format", "date_from", "date_to",
  "min_price_rub", "max_price_rub"];

export function catalogLink(params = new URLSearchParams(), id) {
  const query = params.toString();
  return (id ? "#course/" + id : "#catalog") + (query ? "?" + query : "");
}

function hero() {
  return box("hero", box("hero-copy", el("h1", {}, "Курсы для стоматологов"),
    el("p", {}, "Очное обучение в Ростовской области и онлайн-курсы.")),
    el("div", { class: "hero-art", "aria-hidden": "true" },
      el("img", { class: "hero-tooth", src: "/tooth.svg", alt: "", width: 280, height: 224 })));
}

function card(course, params) {
  const target = catalogLink(params, course.course_id);
  const { dates, hours, multipleDays } = courseSchedule(course);
  return el("article", { class: "card" },
    box("pills", pill(formatName(course.format)), course.levels.map(level => pill(level, "neutral"))),
    el("h3", {}, link(course.title, target)),
    el("p", {}, [dates, multipleDays ? null : hours, course.city?.name].filter(Boolean).join(" · ")),
    box("price-row", el("strong", {}, price(course.price_rub))));
}

function applied(params, filters) {
  const labels = {
    search: value => "Поиск · " + value,
    direction_ids: value => directionName(filters.directions.find(option => String(option.id) === value)?.name),
    level_ids: value => filters.levels.find(option => String(option.id) === value)?.name,
    city_id: value => filters.cities.find(option => String(option.id) === value)?.name,
    format: formatName,
    date_from: value => "С " + (dateInputValue(value) || value),
    date_to: value => "По " + (dateInputValue(value) || value),
    min_price_rub: value => "Цена от " + value + " ₽",
    max_price_rub: value => "Цена до " + value + " ₽",
  };
  return box("pills applied", [...params].map(([key, value]) => {
    const label = labels[key]?.(value);
    if (!label) return null;
    const next = new URLSearchParams(params);
    next.delete(key, value);
    return link(label + " ×", catalogLink(next), "pill");
  }));
}

export async function catalogView({ api, params }) {
  const [filters, page] = await Promise.all([
    api("/filter-options"),
    api("/courses?" + apiQuery(params)).catch(error => {
      if (error.status !== 422) throw error;
      return { items: [], error: error.message };
    }),
  ]);

  const go = data => {
    const query = new URLSearchParams();
    for (const name of fields) {
      for (const raw of data.getAll(name)) {
        const value = raw.trim();
        if (value) query.append(name, name === "date_from" || name === "date_to" ? parseDateInput(value) : value);
      }
    }
    if (query.size) recordGoal("search");
    location.hash = catalogLink(query);
  };
  const directions = filters.directions.map(item => ({ ...item, name: directionName(item.name) }));
  const filterForm = el("form", { id: "filters", class: "panel filter stack" },
    box("filter-head", el("h2", {}, "Фильтры"), link("Сбросить", "#catalog", "link-button")),
    choices("direction_ids", directions, params.getAll("direction_ids"), "Направления", "все"),
    choices("level_ids", filters.levels, params.getAll("level_ids"), "Уровни подготовки", "все"),
    box("pair",
      field("Цена от, ₽", input("min_price_rub", params.get("min_price_rub"), { type: "number", min: 0, step: ".01" })),
      field("Цена до, ₽", input("max_price_rub", params.get("max_price_rub"), { type: "number", min: 0, step: ".01" }))),
    box("pair",
      dateField("Дата с", "date_from", params.get("date_from")),
      dateField("Дата по", "date_to", params.get("date_to"))),
    field("Формат", select("format", formats, params.get("format"), "Любой формат")),
    field("Город", select("city_id", options(filters.cities), params.get("city_id"), "Любой город"),
      "Подходящие онлайн-курсы также появятся в выдаче."),
    box("form-feedback"), button("Применить фильтры"));
  handleForm(filterForm, go);

  const search = box("panel search", input("search", params.get("search"), { form: "filters", type: "search",
    maxlength: 256, placeholder: "Поиск по названию или программе", "aria-label": "Поиск по названию или программе" }),
    el("button", { class: "button", type: "submit", form: "filters" }, "Найти"));

  const grid = box("grid", page.items.map(course => card(course, params)));
  const feedback = box("form-feedback");
  let count = page.items.length;
  let cursor = page.next_cursor;
  const heading = el("h2", {}, count ? "Найдено: " + count + (cursor ? "+" : "") : "Курсы не найдены");
  const more = button("Показать ещё", async () => {
    more.disabled = true;
    feedback.replaceChildren();
    try {
      const query = apiQuery(params);
      query.set("cursor", cursor);
      const next = await api("/courses?" + query);
      grid.append(...next.items.map(course => card(course, params)));
      count += next.items.length;
      cursor = next.next_cursor;
      heading.textContent = "Найдено: " + count + (cursor ? "+" : "");
      more.hidden = !cursor;
    } catch (error) {
      feedback.replaceChildren(message(error.message, true));
    } finally {
      more.disabled = false;
    }
  }, "secondary");
  more.hidden = !cursor;
  return [hero(), search, box("split", filterForm,
    el("section", {}, box("results-head", heading, count ? el("span", { class: "muted" }, "Сначала ближайшие") : null),
      applied(params, filters), page.error ? message(page.error, true) : null,
      count ? grid : box("panel empty stack", el("h3", {}, "Нет курсов по этим условиям"),
        el("p", {}, "Измените даты, бюджет или другие фильтры и повторите поиск."),
        box("", link("Сбросить фильтры", "#catalog", "button secondary"))),
      box("stack", feedback, box("", more))))];
}

export async function courseView({ api, id, params }) {
  const course = await api("/courses/" + id + "?" + apiQuery());
  const { dates, hours, multipleDays } = courseSchedule(course);
  const organizerLink = externalLink(course.external_url);
  if (organizerLink) organizerLink.textContent = Number(course.price_rub) === 0 ? "Записаться на курс" : "Купить курс";
  organizerLink?.addEventListener("click", () => recordGoal("organizer_click"));
  organizerLink?.addEventListener("auxclick", event => {
    if (event.button === 1) recordGoal("organizer_click");
  });
  const detail = (label, value) => box("", el("dt", {}, label), el("dd", {}, value));
  const copy = text => el("p", {}, text || "Не указано");
  const [lecturerName, ...bio] = (course.lecturer || "").split("\n");
  const portrait = { "Алина Морозова": "alina", "Максим Орлов": "maxim",
    "Дарья Волкова": "daria", "Елена Орлова": "elena" }[lecturerName];
  const fictional = bio.includes("Вымышленный лектор учебного каталога.");
  return [
    link("← К результатам поиска", catalogLink(params), "trail"),
    box("detail-hero", box("pills", [...course.directions.map(directionName), ...course.levels].map(label => pill(label, "light"))),
      el("h1", {}, course.title)),
    box("detail-grid", box("stack",
      box("panel body-copy", el("h2", {}, "Программа курса"), el("h3", {}, "Теоретическая часть"),
        copy(course.theory_program), course.practice_program ? [el("hr", { class: "rule" }),
          el("h3", {}, "Практическая часть"), copy(course.practice_program)] : null),
      box("panel body-copy", el("h2", {}, "Требования к участникам"), copy(course.requirements)),
      box("panel body-copy", el("h2", {}, "Лектор"), fictional && portrait
        ? box("lecturer-profile", el("div", { class: "lecturer-portrait portrait-" + portrait, "aria-hidden": "true" }),
          box("stack", el("h3", {}, lecturerName), copy(bio.join("\n"))))
        : copy(course.lecturer))),
      box("panel stack", el("h2", { class: "section-label" }, "Условия участия"),
        el("strong", { class: "cost" }, price(course.price_rub)),
        el("dl", {}, detail("Даты", dates), detail("Время проведения", [hours, multipleDays
          ? el("small", { class: "muted" }, el("br"), "Начало в первый день, окончание в последний") : null]),
          detail("Формат", formatName(course.format)),
          course.city ? detail("Город", course.city.name) : null),
        organizerLink?.hostname === "example.com" ? el("p", { class: "muted" }, "Учебная карточка. Ссылка ведёт на демонстрационную страницу организатора.") : null,
        organizerLink || message("Ссылка организатора недоступна.", true))),
  ];
}
