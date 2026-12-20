import { el, box, link, field, input, select, choices, button, pill, message, courseTime, timeZoneLabel, formats,
  options, handleForm, dateField, parseDateInput, directionName } from "./ui.js?v=russian";

const route = (page, id) => "#" + page + (id ? "/" + id : "");
const statusNames = { unpublished: "Черновик", published: "Опубликован", blocked: "Заблокирован" };
const statusPill = state => pill(statusNames[state], state === "published" ? "" : "neutral");
const textFields = [
  ["title", "Название курса"], ["theory_program", "Теоретическая часть", true],
  ["practice_program", "Практическая часть (необязательно)", true], ["requirements", "Требования к участникам", true],
  ["lecturer", "Сведения о лекторе", true],
];
const roles = [["training_center", "Учебный центр"], ["lecturer", "Лектор"]];
const banner = () => box("form-feedback");
const heading = (title, subtitle) => box("", el("h1", {}, title), subtitle ? el("p", {}, subtitle) : null);

export function loginView({ api, setSession }) {
  const form = el("form", { class: "panel stack" }, el("h2", {}, "Вход в кабинет"),
    field("Логин", input("login", "", { autocomplete: "username", required: true })),
    field("Пароль", input("password", "", { type: "password", autocomplete: "current-password", required: true })),
    banner(), button("Войти"));
  handleForm(form, async data => {
    const session = await api("/auth/login", { method: "POST", body: Object.fromEntries(data) });
    setSession(session);
    location.hash = route({ admin: "admin", organizer: "cabinet", buyer: "catalog" }[session.role]);
  });
  return box("login",
    box("login-side", el("h1", {}, "Вход")), form);
}

export async function organizerView({ api }) {
  const { items } = await api("/organizer/courses");
  const form = el("form", { class: "stack" }, banner(), button("Новый курс"));
  handleForm(form, async () => {
    const draft = await api("/organizer/courses", { method: "POST" });
    location.hash = route("edit", draft.status.course_id);
  });
  return [
    box("page-head", heading("Мои курсы", "Управляйте черновиками и опубликованными курсами."), form),
    items.length ? box("panel table", el("ul", { class: "course-list" },
      el("li", { class: "table-top" }, el("span", {}, "Курс"), el("span", {}, "Статус"), el("span", {}, "Действия")),
      items.map(item => el("li", {}, el("strong", {}, item.title || "Без названия"),
        box("", statusPill(item.publication_state)),
        link("Редактировать", route("edit", item.course_id), "button secondary")))))
      : box("panel empty", el("p", {}, "У вас пока нет курсов.")),
  ];
}

const draftTime = value => value?.slice(0, 19) ?? "";

export async function editorView({ api, id }) {
  const path = "/organizer/courses/" + id;
  const [draft, references] = await Promise.all([api(path), api("/filter-options")]);
  let status = draft.status;
  let savedData = draft.data;
  const data = draft.data;
  const directions = references.directions.map(item => ({ ...item, name: directionName(item.name) }));
  const format = select("format", formats, data.format, "Выберите формат");
  const city = select("city_id", options(references.cities), data.city_id, "Выберите город");
  const defaultZone = data.format === "online" && data.tzid ? data.tzid : "Europe/Moscow";
  const zones = new Set(["Europe/Moscow", "UTC", defaultZone, ...references.cities.map(item => item.tzid),
    ...(Intl.supportedValuesOf?.("timeZone") ?? [])]);
  const zoneOptions = [...zones].map(id => [id, timeZoneLabel(id)])
    .sort((a, b) => a[1].localeCompare(b[1], "ru"));
  const zone = select("tzid", [...zoneOptions, ["custom", "Указать код вручную"]], defaultZone);
  const customZone = input("custom_tzid", "", { required: true });
  const cityField = field("Город проведения", city);
  const zoneField = field("Часовой пояс", zone);
  const customZoneField = field("Код часового пояса", customZone);
  function visibility() {
    cityField.hidden = format.value !== "offline";
    zoneField.hidden = format.value !== "online";
    customZoneField.hidden = zoneField.hidden || zone.value !== "custom";
    customZone.disabled = customZoneField.hidden;
  }
  format.addEventListener("change", visibility);
  zone.addEventListener("change", visibility);
  visibility();

  const feedback = banner();
  const indicator = box("");
  const publish = button("Опубликовать");
  const unpublish = button("Снять с публикации", () => writePublication("unpublish"), "secondary");
  const removeDialog = el("dialog", { class: "panel", "aria-labelledby": "course-delete-title" },
    el("form", { method: "dialog", class: "stack" },
      el("h2", { id: "course-delete-title" }, "Удалить курс?"),
      el("p", {}, "Курс и все его версии будут удалены без возможности восстановления."),
      box("actions",
        el("button", { type: "submit", value: "cancel", class: "button secondary", autofocus: true }, "Отмена"),
        el("button", { type: "submit", value: "confirm", class: "button secondary danger" }, "Удалить"))));
  const remove = button("Удалить курс", () => {
    removeDialog.returnValue = "";
    removeDialog.showModal();
  }, "secondary danger");
  removeDialog.addEventListener("close", async () => {
    if (removeDialog.returnValue !== "confirm") return;
    refresh(true);
    feedback.replaceChildren();
    try {
      await api(path + "/delete", { method: "POST", body: { expected_revision: status.revision } });
      location.hash = route("cabinet");
    } catch (error) {
      showError(error);
      refresh();
    }
  });
  const publication = box("panel stack publish-box", el("h2", { class: "section-label" }, "Публикация"),
    indicator, el("p", { class: "muted" }, "Сохраняйте изменения в черновике. Они появятся в каталоге после публикации."),
    publish, unpublish, remove);
  const conflict = button("Перечитать карточку", () => location.reload(), "secondary");
  conflict.hidden = true;

  const form = el("form", { class: "stack" },
    box("panel stack", el("h2", { class: "section-label" }, "О курсе"),
      textFields.map(([name, label, long]) => field(label, long
        ? el("textarea", { name }, data[name] ?? "")
        : input(name, data[name] ?? ""))),
      choices("direction_ids", directions, data.direction_ids.map(String), "Направления", "выберите"),
      choices("level_ids", references.levels, data.level_ids.map(String), "Уровни подготовки", "выберите")),
    box("panel stack", el("h2", { class: "section-label" }, "Условия участия"),
      field("Формат", format), cityField, zoneField, customZoneField,
      box("pair", dateField("Начало", "starts_at", draftTime(data.starts_at), true),
        dateField("Окончание", "ends_at", draftTime(data.ends_at), true)),
      field("Полная цена, ₽", input("price_rub", data.price_rub, { type: "number", min: 0, step: ".01" }),
        "Укажите 0 для бесплатного курса."),
      field("Ссылка организатора", input("external_url", data.external_url, { type: "url" }))),
    feedback, box("actions", button("Сохранить черновик"), conflict));
  form.id = "course-editor";
  publish.setAttribute("form", form.id);
  const save = form.querySelector('button[type="submit"]');
  const controls = [save, publish, unpublish, remove];

  function refresh(busy = false) {
    indicator.replaceChildren(statusPill(status.publication_state));
    controls.forEach(control => { control.disabled = busy || !conflict.hidden; });
    publish.disabled ||= status.publication_state === "blocked";
    unpublish.hidden = status.publication_state !== "published";
  }

  function showError(error) {
    if (error.code === "revision_conflict") conflict.hidden = false;
    feedback.replaceChildren(message(error.message, true));
  }

  async function writePublication(action) {
    refresh(true);
    feedback.replaceChildren();
    try {
      status = await api(path + "/" + action, { method: "POST", body: { expected_revision: status.revision } });
      feedback.replaceChildren(message(action === "publish" ? "Курс опубликован в каталоге." : "Курс снят с публикации."));
    } catch (error) {
      showError(error);
    } finally {
      refresh();
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (save.disabled) return;
    refresh(true);
    feedback.replaceChildren();
    const values = new FormData(form);
    const get = name => values.get(name)?.trim() || null;
    const timeZone = (format.value === "offline"
      ? references.cities.find(item => String(item.id) === city.value)?.tzid
      : zone.value === "custom" ? get("custom_tzid") : zone.value) || "Europe/Moscow";
    const text = Object.fromEntries(textFields.map(([name]) => [name, get(name)]));
    try {
      if (!customZone.disabled) {
        try {
          new Intl.DateTimeFormat("ru-RU", { timeZone });
        } catch {
          throw new Error("Укажите правильный код часового пояса.");
        }
      }
      const fieldTime = name => courseTime(parseDateInput(get(name), true), timeZone,
        timeZone === savedData.tzid ? savedData[name] : null);
      const saved = await api(path, { method: "PATCH", body: {
        ...text, expected_revision: status.revision, format: get("format"),
        city_id: format.value === "offline" && city.value ? Number(city.value) : null,
        tzid: format.value === "online" ? timeZone : null,
        starts_at: fieldTime("starts_at"), ends_at: fieldTime("ends_at"),
        price_rub: get("price_rub"), external_url: get("external_url"),
        direction_ids: values.getAll("direction_ids").map(Number), level_ids: values.getAll("level_ids").map(Number),
      } });
      status = saved.status;
      savedData = saved.data;
      if (event.submitter === publish) await writePublication("publish");
      else feedback.replaceChildren(message("Черновик сохранён."));
    } catch (error) {
      showError(error);
    } finally {
      refresh();
    }
  });
  refresh();
  return [link("← Мои курсы", "#cabinet", "trail"), box("page-head", heading(data.title || "Новый курс")),
    box("editor-grid", form, publication), removeDialog];
}

export function adminView({ api }) {
  const result = box("stack");
  const form = el("form", { class: "panel stack" }, el("h2", {}, "Создать кабинет"),
    field("Название организатора", input("name", "", { required: true, maxlength: 256 })),
    field("Тип организатора", select("kind", roles, "training_center")),
    field("Логин", input("login", "", { required: true, autocomplete: "off", maxlength: 256 })),
    field("Временный пароль", input("password", "", { required: true, type: "password", autocomplete: "new-password" })),
    banner(), box("", button("Создать кабинет")));
  handleForm(form, async data => {
    const account = await api("/admin/organizers", { method: "POST", body: Object.fromEntries(data) });
    form.reset();
    form.querySelector(".form-feedback").append(message("Кабинет создан. Логин: " + account.login));
    result.replaceChildren(accountPanel(account));
  });
  const lookup = el("form", { class: "panel stack" }, el("h2", {}, "Найти кабинет"),
    field("Логин организатора", input("login", "", { required: true })), banner(), box("", button("Найти", null, "secondary")));
  handleForm(lookup, async data => {
    const page = await api("/admin/organizers?" + new URLSearchParams(data));
    result.replaceChildren(...page.items.map(accountPanel));
    if (!page.items.length) result.append(message("Кабинет не найден."));
  });

  function accountPanel(account) {
    const path = "/admin/organizers/" + account.organizer_id;
    const feedback = banner();
    const access = button(account.enabled ? "Отключить доступ" : "Вернуть доступ", async () => {
      access.disabled = true;
      feedback.replaceChildren();
      try {
        const updated = await api(path + "/access", { method: "PATCH", body: { enabled: !account.enabled } });
        panel.replaceWith(accountPanel(updated));
      } catch (error) {
        feedback.append(message(error.message, true));
        access.disabled = false;
      }
    }, "secondary");
    const reset = el("form", { class: "stack" },
      field("Новый пароль", input("password", "", { required: true, type: "password", autocomplete: "new-password" })),
      banner(), box("", button("Сменить пароль", null, "secondary")));
    handleForm(reset, async data => {
      await api(path + "/password", { method: "PATCH", body: Object.fromEntries(data) });
      reset.reset();
      reset.querySelector(".form-feedback").append(message("Пароль изменён."));
    });
    const panel = box("panel stack", el("strong", {}, account.name),
      el("p", {}, account.login + " · " + (account.enabled ? "Доступ активен" : "Доступ отключён")), feedback,
      box("", access), reset);
    return panel;
  }

  const moderation = el("form", { class: "panel stack" }, el("h2", {}, "Модерация"),
    field("Номер карточки", input("course_id", "", { required: true, pattern: "[1-9][0-9]*", inputmode: "numeric" })),
    banner(), box("", button("Найти карточку", null, "secondary")));
  const moderationResult = box("stack");
  const allCourses = button("Все курсы", () => loadAllCourses(), "secondary");
  let listVersion = 0;
  async function loadAllCourses(cursor) {
    const version = cursor ? listVersion : ++listVersion;
    allCourses.disabled = true;
    try {
      const page = await api("/admin/courses" + (cursor ? "?cursor=" + encodeURIComponent(cursor) : ""));
      if (version !== listVersion) return;
      if (cursor) moderationResult.querySelector(".moderation-more")?.remove();
      else moderationResult.replaceChildren();
      moderationResult.append(...page.items.map(moderationPanel));
      if (!cursor && !page.items.length) moderationResult.append(message("Курсов пока нет."));
      if (page.next_cursor) {
        const more = button("Показать ещё курсы", async () => {
          more.disabled = true;
          try { await loadAllCourses(page.next_cursor); } finally { more.disabled = false; }
        }, "secondary");
        moderationResult.append(box("moderation-more", more));
      }
    } catch (error) {
      if (version === listVersion) moderationResult.append(message(error.message, true));
    } finally {
      allCourses.disabled = false;
    }
  }
  handleForm(moderation, async data => {
    const version = ++listVersion;
    const page = await api("/admin/courses?" + new URLSearchParams(data));
    if (version !== listVersion) return;
    moderationResult.replaceChildren(...page.items.map(moderationPanel));
    if (!page.items.length) moderationResult.append(message("Карточка не найдена."));
  });

  function moderationPanel(course) {
    const feedback = banner();
    const blocked = course.publication_state === "blocked";
    const toggle = button(blocked ? "Разрешить публикацию" : "Заблокировать публикацию", async () => {
      toggle.disabled = true;
      feedback.replaceChildren();
      try {
        const updated = await api("/admin/courses/" + course.course_id + (blocked ? "/permit-publication" : "/block"),
          { method: "POST", body: { expected_revision: course.revision } });
        panel.replaceWith(moderationPanel({ ...course, ...updated }));
      } catch (error) {
        feedback.append(message(error.message, true));
        toggle.disabled = false;
      }
    }, "secondary");
    const panel = box("panel stack", el("h3", {}, course.title || "Курс без названия"),
      el("p", { class: "muted" }, "Карточка № " + course.course_id + " · " + course.organizer_name),
      box("", statusPill(course.publication_state)), feedback, box("", toggle));
    return panel;
  }
  return [box("page-head", heading("Администрирование"), allCourses),
    box("detail-grid", box("stack", form, lookup, result), box("stack", moderation, moderationResult))];
}

