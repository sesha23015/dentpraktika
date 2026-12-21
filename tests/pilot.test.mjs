import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";
import { chromium } from "playwright";

const origin = new URL(process.env.DENTCOURSE_TEST_ORIGIN || "https://localhost:8443");
assert.ok(["localhost", "127.0.0.1"].includes(origin.hostname), "Run browser checks on an isolated local instance");
const adminPassword = process.env.DENTCOURSE_DEMO_ADMIN_PASSWORD || process.env.DENTCOURSE_DEMO_PASSWORD;
const demoOrganizerPassword = process.env.DENTCOURSE_DEMO_ORGANIZER_PASSWORD || process.env.DENTCOURSE_DEMO_PASSWORD;
assert.ok(adminPassword, "Set DENTCOURSE_DEMO_ADMIN_PASSWORD or DENTCOURSE_DEMO_PASSWORD for demo-admin");
assert.ok(demoOrganizerPassword, "Set DENTCOURSE_DEMO_ORGANIZER_PASSWORD or DENTCOURSE_DEMO_PASSWORD for demo-organizer");
const video = process.env.DENTCOURSE_RECORD_DIR;

async function browserFixture(t, timezoneId) {
  const browser = await chromium.launch({ executablePath: process.env.DENTCOURSE_BROWSER || undefined });
  const context = await browser.newContext({
    baseURL: origin.href, ignoreHTTPSErrors: true,
    timezoneId, locale: "en-US",
    viewport: { width: 1280, height: 900 },
    ...(video ? { recordVideo: { dir: video, size: { width: 1280, height: 900 } } } : {}),
  });
  t.after(async () => {
    await context.close();
    await browser.close();
  });
  return context;
}

async function signIn(page, username, credential) {
  await page.goto(origin + "#login");
  await page.getByLabel("Логин", { exact: true }).fill(username);
  await page.getByLabel("Пароль", { exact: true }).fill(credential);
  await page.getByRole("button", { name: "Войти", exact: true }).click();
  await page.waitForURL(/#(?:admin|cabinet)$/);
}

const hold = async (ms = 4000) => {
  if (video) await new Promise(resolve => setTimeout(resolve, ms));
};

function futureTime(offset, times) {
  const day = new Date(Date.now() + offset * 86400000).toISOString().slice(0, 10);
  return day.split("-").reverse().join(".") + " " + times;
}

test("P1.2: администратор создаёт кабинет, организатор публикует и обновляет курс, посетитель находит его", { timeout: 125000 }, async t => {
  const context = await browserFixture(t, "Europe/Moscow");
  const page = await context.newPage();
  const marker = randomUUID().slice(0, 8);
  const organizer = "pilot-" + marker;
  const organizerPassword = "test-" + randomUUID();
  const title = video ? "Изоляция рабочего поля: практический курс" : "Изоляция рабочего поля: практикум " + marker;
  const search = video ? "изоляция рабочего поля" : marker;
  const requirements = video ? "Базовые знания анатомии зуба." : "Минимум базовых знаний. <script>";
  const external = "https://example.com/course/" + marker;
  await context.route(external, route => route.fulfill({
    status: 200, contentType: "text/html; charset=utf-8",
    body: "<title>Учебный центр</title><h1>Страница организатора курса</h1>",
  }));
  if (video) {
    await page.goto(origin + "#catalog");
    await page.getByRole("heading", { name: "Курсы для стоматологов" }).waitFor();
    await page.evaluate(() => window.scrollTo(0, 0));
    await hold(6000);
  }
  await signIn(page, "demo-admin", adminPassword);
  await page.getByRole("heading", { name: "Администрирование" }).waitFor();
  const authCookie = (await context.cookies()).find(cookie => cookie.name === "__Host-dentcourse_session");
  assert.ok(authCookie?.httpOnly && authCookie.secure);
  assert.equal(authCookie.sameSite, "Lax");
  await hold(6500);
  await page.getByLabel("Название организатора").fill("Демо-центр «Практикум»");
  await page.getByLabel("Логин", { exact: true }).fill(organizer);
  await page.getByLabel("Временный пароль").fill(organizerPassword);
  await page.getByRole("button", { name: "Создать кабинет" }).click();
  await page.getByText("Кабинет создан. Логин: " + organizer, { exact: true }).waitFor();
  await hold(5500);
  await page.getByRole("button", { name: "Выйти" }).click();
  await page.getByRole("link", { name: "Вход" }).waitFor();

  await signIn(page, organizer, organizerPassword);
  await page.getByRole("heading", { name: "Мои курсы" }).waitFor();
  await hold(4500);
  await page.getByRole("button", { name: "Новый курс" }).click();
  await page.getByLabel("Название курса").fill(title);
  await page.getByLabel("Теоретическая часть").fill("Выбор клампа, платка и рамки. Разбор типовых ошибок.");
  await page.getByLabel("Практическая часть (необязательно)").fill("Отработка изоляции на учебных моделях.");
  await page.getByLabel("Требования к участникам").fill(requirements);
  await page.getByLabel("Сведения о лекторе").fill("Вымышленный лектор");
  await page.getByText("Направления · выберите", { exact: true }).click();
  await page.getByLabel("Эндодонтия", { exact: true }).check();
  await page.getByText("Уровни подготовки · выберите", { exact: true }).click();
  await page.getByLabel("Базовый", { exact: true }).check();
  await page.getByLabel("Формат", { exact: true }).selectOption("online");
  const zoneSelect = page.getByLabel("Часовой пояс", { exact: true });
  assert.equal(await zoneSelect.inputValue(), "Europe/Moscow");
  assert.equal(await zoneSelect.locator("option:checked").textContent(), "Москва");
  assert.ok((await zoneSelect.locator("option").allTextContents()).every(label => !/[A-Za-z]/.test(label)));
  await zoneSelect.selectOption({ value: "UTC" });
  assert.equal(await zoneSelect.locator("option:checked").textContent(), "Всемирное координированное время");
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await page.getByText("Черновик сохранён.", { exact: true }).waitFor();
  const draftId = page.url().split("/").at(-1);
  const draft = await (await page.request.get("/api/v1/organizer/courses/" + draftId)).json();
  assert.equal(draft.data.tzid, "UTC");
  await zoneSelect.selectOption({ label: "Указать код вручную" });
  const customZone = page.getByLabel("Код часового пояса");
  await customZone.fill("invalid-zone");
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await page.getByText("Укажите правильный код часового пояса.", { exact: true }).waitFor();
  await customZone.fill("Europe/Moscow");
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await page.getByText("Черновик сохранён.", { exact: true }).waitFor();
  const manualZoneDraft = await (await page.request.get("/api/v1/organizer/courses/" + draftId)).json();
  assert.equal(manualZoneDraft.data.tzid, "Europe/Moscow");
  await page.getByLabel("Формат", { exact: true }).selectOption("offline");
  await page.getByLabel("Город проведения").selectOption({ label: "Ростов-на-Дону" });
  await page.getByLabel("Начало", { exact: true }).fill(futureTime(45, "10:00"));
  await page.getByLabel("Окончание", { exact: true }).fill(futureTime(46, "15:00"));
  await page.getByLabel("Полная цена, ₽").fill("14500.50");
  await page.getByLabel("Ссылка организатора").fill(external);
  await hold(6000);
  await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
  await page.getByText("Курс опубликован в каталоге.", { exact: true }).waitFor();
  const courseId = page.url().split("/").at(-1);
  await hold(5500);

  await page.getByLabel("Название курса").fill(title + " — расширенная программа");
  await page.getByRole("button", { name: "Сохранить черновик" }).click();
  await page.getByText("Черновик сохранён.", { exact: true }).waitFor();
  const result = await page.request.get("/api/v1/courses/" + courseId);
  assert.equal((await result.json()).title, title);
  await hold(4500);
  await page.getByRole("button", { name: "Выйти" }).click();
  await page.getByRole("searchbox").fill(search);
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  await page.getByRole("heading", { name: title, exact: true }).waitFor();
  await hold(6000);
  const courseResponse = page.waitForResponse(response =>
    new URL(response.url()).pathname === "/api/v1/courses/" + courseId);
  await page.locator("article").filter({ has: page.getByRole("heading", { name: title, exact: true }) })
    .getByRole("link", { name: title, exact: true }).click();
  await page.getByRole("heading", { name: "Программа курса" }).waitFor();
  assert.equal(await page.title(), "ДентКурс — курсы для стоматологов");
  assert.equal(await page.getByRole("link", { name: "ДентКурс", exact: true }).count(), 1);
  const published = await (await courseResponse).json();
  assert.equal(published.display_tzid, "Europe/Moscow");
  await page.getByText("Даты", { exact: true }).waitFor();
  const hours = page.locator("dl > div").filter({ has: page.getByText("Время проведения", { exact: true }) });
  assert.match(await hours.locator("dd").innerText(), /^10:00–15:00 МСК/);
  assert.match(await hours.locator("dd").innerText(), /Начало в первый день, окончание в последний/);
  await page.getByText(requirements, { exact: true }).waitFor();
  assert.equal(await page.locator("main script").count(), 0);
  assert.match(await page.locator(".cost").innerText(), /14\s500,5\s₽/);
  const cta = page.getByRole("link", { name: "Купить курс" });
  assert.equal(await cta.getAttribute("href"), external);
  await hold(9000);
  const opened = context.waitForEvent("page");
  await cta.click();
  const externalPage = await opened;
  await externalPage.waitForURL(external);
  await externalPage.getByRole("heading", { name: "Страница организатора курса" }).waitFor();
  await externalPage.close();
  if (video) {
    await page.goto(external);
    await hold(5500);
    await page.goBack();
  }
  await page.getByRole("link", { name: "К результатам поиска" }).click();
  assert.equal(await page.getByRole("searchbox").inputValue(), search);
  await hold(3500);

  await signIn(page, "demo-organizer", demoOrganizerPassword);
  await page.getByRole("heading", { name: "Мои курсы" }).waitFor();
  const privateCard = await page.request.get("/api/v1/organizer/courses/" + courseId);
  assert.equal(privateCard.status(), 404);
  assert.ok(!(await privateCard.text()).includes(title));
  if (!video) {
    const token = (await (await page.request.get("/api/v1/auth/session")).json()).csrf_token;
    const forbiddenDelete = await page.request.post("/api/v1/organizer/courses/" + courseId + "/delete", {
      headers: { Origin: origin.origin, "X-CSRF-Token": token }, data: { expected_revision: 1 },
    });
    assert.equal(forbiddenDelete.status(), 404);
  }
  await page.getByRole("button", { name: "Выйти" }).click();
  await page.getByRole("link", { name: "Вход" }).waitFor();

  await signIn(page, organizer, organizerPassword);
  await page.goto(origin + "#edit/" + courseId);
  await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
  await page.getByText("Курс опубликован в каталоге.", { exact: true }).waitFor();
  assert.equal((await (await page.request.get("/api/v1/courses/" + courseId)).json()).title,
    title + " — расширенная программа");
  await page.getByRole("button", { name: "Снять с публикации" }).click();
  await page.getByText("Курс снят с публикации.", { exact: true }).waitFor();
  assert.equal((await page.request.get("/api/v1/courses/" + courseId)).status(), 404);
  await hold(5000);
  if (video) return;

  await page.getByRole("button", { name: "Выйти", exact: true }).click();
  await page.getByRole("link", { name: "Вход", exact: true }).waitFor();
  await signIn(page, "demo-admin", adminPassword);
  await page.getByRole("button", { name: "Все курсы", exact: true }).click();
  await page.getByRole("heading", { name: "Эндодонтия с нуля", exact: true }).waitFor();
  const number = page.getByLabel("Номер карточки");
  await page.getByRole("button", { name: "Найти карточку", exact: true }).click();
  assert.equal(await number.evaluate(input => input.validationMessage), "Заполните это поле.");
  await number.fill(courseId);
  await page.getByRole("button", { name: "Найти карточку", exact: true }).click();
  await page.getByRole("heading", { name: "Эндодонтия с нуля", exact: true }).waitFor({ state: "hidden" });
  const coursePanel = page.locator(".panel").filter({ has: page.getByRole("heading", { name: title + " — расширенная программа", exact: true }) });
  await coursePanel.getByRole("button", { name: "Заблокировать публикацию" }).click();
  await coursePanel.getByRole("button", { name: "Разрешить публикацию" }).click();
  await coursePanel.getByRole("button", { name: "Заблокировать публикацию" }).waitFor();

  await page.getByLabel("Логин организатора").fill(organizer);
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  const updatedPassword = randomUUID();
  await page.getByLabel("Новый пароль").fill(updatedPassword);
  await page.getByRole("button", { name: "Сменить пароль" }).click();
  await page.getByText("Пароль изменён.", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Отключить доступ" }).click();
  await page.getByRole("button", { name: "Вернуть доступ" }).click();
  await page.getByRole("button", { name: "Отключить доступ" }).waitFor();
  await page.getByRole("button", { name: "Выйти", exact: true }).click();
  await page.getByRole("link", { name: "Вход", exact: true }).waitFor();

  await signIn(page, organizer, updatedPassword);
  await page.goto(origin + "#edit/" + courseId);
  await page.getByRole("button", { name: "Опубликовать", exact: true }).click();
  await page.getByText("Курс опубликован в каталоге.", { exact: true }).waitFor();
  await page.getByRole("button", { name: "Удалить курс", exact: true }).click();
  const deleteDialog = page.getByRole("dialog", { name: "Удалить курс?" });
  await deleteDialog.getByRole("button", { name: "Отмена", exact: true }).click();
  assert.equal((await page.request.get("/api/v1/courses/" + courseId)).status(), 200);
  await page.getByRole("button", { name: "Удалить курс", exact: true }).click();
  await deleteDialog.getByRole("button", { name: "Удалить", exact: true }).click();
  await page.getByRole("heading", { name: "Мои курсы", exact: true }).waitFor();
  assert.equal((await page.request.get("/api/v1/organizer/courses/" + courseId)).status(), 404);
  assert.equal((await page.request.get("/api/v1/courses/" + courseId)).status(), 404);
});

test("P1.1: запрос по программе, фильтры по городу и цене, пустой результат и сброс", { skip: Boolean(video), timeout: 40000 }, async t => {
  const context = await browserFixture(t);
  const page = await context.newPage();
  await page.goto(origin + "#catalog");
  await page.getByLabel("Город", { exact: false }).selectOption({ label: "Ростов-на-Дону" });
  await page.getByRole("button", { name: "Применить фильтры" }).click();
  await page.getByRole("heading", { name: "Коффердам: работа в боковом отделе" }).waitFor({ state: "hidden" });
  await page.getByRole("heading", { name: "Эндодонтия с нуля", exact: true }).waitFor();
  await page.getByRole("heading", { name: "Дентальная фотография на старте", exact: true }).waitFor();
  assert.equal(await page.getByRole("heading", { name: "Коффердам: работа в боковом отделе" }).count(), 0);
  await page.getByRole("searchbox").fill("баланс белого");
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  await page.getByRole("heading", { name: "Найдено: 1", exact: true }).waitFor();
  await page.getByRole("heading", { name: "Дентальная фотография на старте", exact: true }).waitFor();
  await page.getByText("Бесплатно", { exact: true }).waitFor();
  await page.getByLabel("Цена от, ₽").fill("1");
  await page.getByRole("button", { name: "Применить фильтры" }).click();
  await page.getByText("Нет курсов по этим условиям", { exact: true }).waitFor();
  await page.getByRole("link", { name: "Сбросить фильтры", exact: true }).click();
  await page.getByRole("heading", { name: "Коффердам: работа в боковом отделе", exact: true }).waitFor();
  assert.equal(await page.getByRole("searchbox").inputValue(), "");

  const dateFrom = page.getByLabel("Дата с", { exact: true });
  await dateFrom.fill("31.02.2027");
  await page.getByRole("button", { name: "Применить фильтры" }).click();
  await page.getByRole("alert").filter({ hasText: "Введите дату в формате ДД.ММ.ГГГГ." }).waitFor();
  await dateFrom.fill("01.01.2000");
  await page.getByRole("button", { name: "Применить фильтры" }).click();
  await page.getByRole("link", { name: "С 01.01.2000 ×", exact: true }).waitFor();
  assert.match(page.url(), /date_from=2000-01-01/);
  assert.equal(await dateFrom.inputValue(), "01.01.2000");
  await page.getByText("Направления · все", { exact: true }).click();
  await page.getByRole("checkbox", { name: "Зуботехника, автоматизированное проектирование и изготовление" }).waitFor();
});


test("Метрика: отказ сохраняется, согласие включает три цели, отзыв отключает счётчик", { skip: Boolean(video), timeout: 40000 }, async t => {
  const context = await browserFixture(t);
  const page = await context.newPage();
  let configRequests = 0;
  let scriptRequests = 0;
  await context.route("**/metrika-config.json", route => {
    configRequests++;
    return route.fulfill({ json: { counterId: 123456 } });
  });
  await context.route("https://mc.yandex.ru/metrika/tag.js?id=123456", route => {
    scriptRequests++;
    return route.fulfill({ contentType: "application/javascript", body: `
      window.metrikaCalls = window.ym.a.map(call => Array.from(call));
      window.ym = (...call) => window.metrikaCalls.push(call);
    ` });
  });
  await context.route("https://example.com/", route => route.fulfill({ body: "Organizer" }));

  await page.goto(origin + "#catalog");
  await page.getByRole("link", { name: "Как обрабатываются данные" }).click();
  await page.getByRole("heading", { name: "Обработка данных для аналитики" }).waitFor();
  await page.getByRole("link", { name: "Вернуться в каталог" }).click();
  await page.getByRole("button", { name: "Отклонить" }).click();
  await page.reload();
  await page.getByRole("link", { name: "Эндодонтия с нуля", exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Настройки аналитики" }).count(), 1);
  assert.equal(configRequests, 0);
  assert.equal(scriptRequests, 0);

  await page.getByRole("button", { name: "Настройки аналитики" }).click();
  await page.getByRole("button", { name: "Разрешить аналитику" }).click();
  await page.waitForFunction(() => window.metrikaCalls?.some(call => call[1] === "init"));
  await page.getByRole("searchbox").fill("эндодонтия");
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  await page.getByRole("link", { name: "Поиск · эндодонтия ×", exact: true }).waitFor();
  await page.getByRole("link", { name: "Эндодонтия с нуля", exact: true }).click();
  const popup = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Купить курс", exact: true }).click();
  await (await popup).close();
  await page.waitForFunction(() => window.metrikaCalls?.some(call => call[2] === "organizer_click"));
  assert.deepEqual(await page.evaluate(() => window.metrikaCalls.filter(call => call[1] === "reachGoal")), [
    [123456, "reachGoal", "search"],
    [123456, "reachGoal", "course_open"],
    [123456, "reachGoal", "organizer_click"],
  ]);
  assert.equal(scriptRequests, 1);
  assert.equal(configRequests, 1);

  await page.getByRole("button", { name: "Настройки аналитики" }).click();
  const reloaded = page.waitForEvent("load");
  await page.getByRole("button", { name: "Отклонить" }).click();
  await reloaded;
  await page.getByRole("link", { name: "Купить курс", exact: true }).waitFor();
  assert.equal(await page.evaluate(() => typeof window.ym), "undefined");
  assert.equal(scriptRequests, 1);
  assert.equal(configRequests, 1);
});

test("Покупка открывает сайт организатора, форма входа доступна без регистрации", { skip: Boolean(video), timeout: 40000 }, async t => {
  const context = await browserFixture(t);
  const page = await context.newPage();
  await context.route("https://example.com/", route => route.fulfill({ body: "Organizer" }));
  await page.goto(origin + "#catalog");
  await page.getByRole("searchbox").fill("эндодонтия");
  await page.getByRole("button", { name: "Найти", exact: true }).click();
  await page.getByRole("link", { name: "Поиск · эндодонтия ×", exact: true }).waitFor();
  await page.getByRole("link", { name: "Эндодонтия с нуля", exact: true }).click();
  const opened = context.waitForEvent("page");
  await page.getByRole("link", { name: "Купить курс", exact: true }).click();
  const organizer = await opened;
  await organizer.waitForURL("https://example.com/");
  await organizer.close();
  assert.equal(await page.getByRole("link", { name: "Создать учебный аккаунт" }).count(), 0);
  await page.getByRole("button", { name: "Разрешить аналитику" }).waitFor();

  await page.getByRole("link", { name: "Вход", exact: true }).click();
  await page.getByRole("heading", { name: "Вход в кабинет" }).waitFor();
  assert.equal(await page.locator('a[href="#register"]').count(), 0);
  assert.equal(await page.getByRole("button", { name: "Зарегистрироваться" }).count(), 0);

  await page.goto(origin + "#register");
  await page.getByRole("alert").filter({ hasText: "Страница не найдена." }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Зарегистрироваться" }).count(), 0);
});
