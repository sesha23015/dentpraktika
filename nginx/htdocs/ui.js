export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (value == null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...children.flat(Infinity).filter(child => child != null));
  return node;
}

export const box = (className, ...children) => el("div", { class: className }, ...children);
export const link = (label, href, className = "") => el("a", { href, class: className }, label);
export const button = (label, onclick, style = "") =>
  el("button", { class: "button " + style, type: onclick ? "button" : "submit", onclick }, label);
export const pill = (label, style = "") => el("span", { class: "pill " + style }, label);
let fieldId = 0;
export function field(label, control, hint) {
  const id = "field-" + (++fieldId);
  control.id = id;
  if (hint) control.setAttribute("aria-describedby", id + "-hint");
  return box("field", el("label", { for: id }, label), control,
    hint ? el("small", { id: id + "-hint" }, hint) : null);
}
export const input = (name, value = "", attrs = {}) =>
  el("input", { name, value, ...attrs });
export const select = (name, choices, value, blank, attrs = {}) =>
  el("select", { name, ...attrs }, blank != null && el("option", { value: "" }, blank),
    choices.map(([id, label]) => el("option", { value: id, selected: String(id) === String(value) }, label)));

export function choices(name, items, selected, title, placeholder) {
  return el("details", { class: "field" }, el("summary", {}, title + " · " + (selected.length || placeholder)),
    box("options", items.map(({ id, name: label }) =>
      el("label", {}, input(name, id, { type: "checkbox", checked: selected.includes(String(id)) }), label))));
}

function isRussianText(text) {
  return typeof text === "string" && /\p{Script=Cyrillic}/u.test(text)
    && !/(?!\p{Script=Cyrillic})\p{Letter}/u.test(text);
}

export function message(text, isError = false) {
  const content = isError && !isRussianText(text) ? "Не удалось выполнить действие. Повторите попытку." : text;
  return el("div", { class: "notice" + (isError ? " error" : ""), role: isError ? "alert" : "status" }, content);
}

export function handleForm(form, handler) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const submit = event.submitter;
    if (submit?.disabled) return;
    if (submit) submit.disabled = true;
    const feedback = form.querySelector(".form-feedback");
    feedback?.replaceChildren();
    try {
      await handler(new FormData(form), submit);
    } catch (error) {
      feedback?.replaceChildren(message(error.message, true));
    } finally {
      if (submit) submit.disabled = false;
    }
  });
}

export function externalLink(value) {
  try {
    const url = new URL(value);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return null;
    return el("a", { href: value, target: "_blank", rel: "noopener noreferrer", class: "button" }, "К организатору ↗");
  } catch {
    return null;
  }
}

const money = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
const day = new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "long", year: "numeric" });
const time = new Intl.DateTimeFormat("ru-RU", { hour: "2-digit", minute: "2-digit" });

export const price = value => Number(value) === 0 ? "Бесплатно" : money.format(Number(value)) + " ₽";
export const formats = [["offline", "Очно"], ["online", "Онлайн"]];
export const formatName = value => formats.find(([id]) => id === value)?.[1] ?? "Формат не указан";
export const options = items => items.map(({ id, name }) => [id, name]);
export const directionName = name => name === "Зуботехника и CAD/CAM"
  ? "Зуботехника, автоматизированное проектирование и изготовление" : name;

const dateInputFormat = "ДД.ММ.ГГГГ";
const dateTimeInputFormat = dateInputFormat + " ЧЧ:ММ";

export function dateInputValue(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}:\d{2})(?::(\d{2}))?)?$/.exec(value ?? "");
  if (!match) return "";
  const [, year, month, day, time, seconds] = match;
  return day + "." + month + "." + year + (time ? " " + time + (seconds && seconds !== "00" ? ":" + seconds : "") : "");
}

export function dateField(label, name, value, withTime = false) {
  const example = withTime ? dateTimeInputFormat : dateInputFormat;
  return field(label, input(name, dateInputValue(value), { placeholder: example }), "Формат: " + example);
}

export function parseDateInput(value, withTime = false) {
  if (!value) return null;
  const match = /^(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}:\d{2}(?::\d{2})?))?$/.exec(value);
  if (match) {
    const [, day, month, year, time] = match;
    value = year + "-" + month + "-" + day + (time ? "T" + time : "");
  }
  const format = withTime ? /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$/ : /^\d{4}-\d{2}-\d{2}$/;
  if (format.test(value) && !value.startsWith("0000")) {
    const date = new Date(withTime ? value + "Z" : value);
    if (Number.isFinite(date.getTime()) && date.toISOString().startsWith(value)) return value;
  }
  throw new Error(withTime ? "Введите дату и время в формате " + dateTimeInputFormat + "."
    : "Введите дату в формате " + dateInputFormat + ".");
}

export function timeZoneLabel(timeZone) {
  if (timeZone === "Europe/Moscow") return "Москва";
  try {
    const name = timeZoneName => new Intl.DateTimeFormat("ru-RU", { timeZone, timeZoneName })
      .formatToParts().find(part => part.type === "timeZoneName")?.value;
    const short = name("shortGeneric");
    if (isRussianText(short)) return short;
    const long = name("long");
    if (isRussianText(long)) return long;
    const offset = name("longOffset")?.match(/[+−-]\d{2}:\d{2}$/u)?.[0];
    if (offset) return "Смещение от всемирного времени " + offset;
  } catch {
    // An older browser may lack this time zone or these formatting options.
  }
  return "Часовой пояс без названия";
}

export function dateRange(course, withTime = false) {
  const { starts_at, ends_at, display_tzid } = course;
  const zone = display_tzid || "Europe/Moscow";
  const fmt = new Intl.DateTimeFormat("ru-RU", { ...day.resolvedOptions(), timeZone: zone });
  const start = new Date(starts_at);
  const end = new Date(ends_at);
  if (!withTime) return fmt.formatRange(start, end);
  const clock = new Intl.DateTimeFormat("ru-RU", { ...time.resolvedOptions(), timeZone: zone });
  return fmt.format(start) + ", " + clock.format(start) + " — " + fmt.format(end) + ", " + clock.format(end) + " (" + timeZoneLabel(zone) + ")";
}

export function courseTime(value, zone, previous) {
  if (!value) return null;
  if (previous?.slice(0, 19) === (value.length === 16 ? value + ":00" : value)) return previous;
  const date = new Date(value + "Z");
  const parts = new Intl.DateTimeFormat("en-GB", { timeZone: zone, year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });
  const localMillis = instant => {
    const p = Object.fromEntries(parts.formatToParts(instant).map(({ type, value }) => [type, value]));
    return Date.parse(p.year + "-" + p.month + "-" + p.day + "T" + p.hour + ":" + p.minute + ":" + p.second + "Z");
  };
  let instant = date.getTime();
  for (let attempt = 0; attempt < 3; attempt++) {
    const difference = date.getTime() - localMillis(instant);
    if (!difference) return new Date(instant).toISOString();
    instant += difference;
  }
  throw new Error("Это местное время недоступно в часовом поясе курса. Выберите другое время.");
}

