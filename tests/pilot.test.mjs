import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { test } from "node:test";
import { chromium } from "playwright";

const origin = new URL(process.env.DENTCOURSE_TEST_ORIGIN || "https://localhost:8443");
assert.ok(["localhost", "127.0.0.1"].includes(origin.hostname), "Run browser checks on an isolated local instance");
const password = process.env.DENTCOURSE_DEMO_PASSWORD;
assert.ok(password, "Set DENTCOURSE_DEMO_PASSWORD to the password for the local demo");
const video = process.env.DENTCOURSE_RECORD_DIR;

async function browserFixture(t) {
  const browser = await chromium.launch({ executablePath: process.env.DENTCOURSE_BROWSER || undefined });
  const context = await browser.newContext({
    baseURL: origin.href, ignoreHTTPSErrors: true,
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
  return day + "T" + times;
}

test("P1.2: администратор создаёт кабинет, организатор публикует и обновляет курс, посетитель находит его", { timeout: 125000 }, async t => {
  const context = await browserFixture(t);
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
    await page.getByRole("button", { name: "Отклонить аналитику" }).click();
    await page.getByRole("heading", { name: "Курсы для стоматологов" }).waitFor();
    await page.evaluate(() => window.scrollTo(0, 0));
    await hold(6000);
  }
  await signIn(page, "demo-admin", password);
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
  await page.locator("article").filter({ has: page.getByRole("heading", { name: title, exact: true }) })
    .getByRole("link", { name: title, exact: true }).click();
  await page.getByRole("heading", { name: "Программа курса" }).waitFor();
  await page.getByText(requirements, { exact: true }).waitFor();
  assert.equal(await page.locator("main script").count(), 0);
  assert.match(await page.locator(".cost").innerText(), /14\s500,5\s₽/);
  const cta = page.getByRole("link", { name: "К организатору" });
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

  await signIn(page, "demo-organizer", password);
  await page.getByRole("heading", { name: "Мои курсы" }).waitFor();
  const privateCard = await page.request.get("/api/v1/organizer/courses/" + courseId);
  assert.equal(privateCard.status(), 404);
  assert.ok(!(await privateCard.text()).includes(title));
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
});

test("Аналитика считает действия в каталоге и доступна только администратору",
  { skip: Boolean(video), timeout: 40000 }, async t => {
    const context = await browserFixture(t);
    const page = await context.newPage();
    const report = "/api/v1/admin/analytics";
    assert.equal((await page.request.get(report)).status(), 401);
    await signIn(page, "demo-organizer", password);
    assert.equal((await page.request.get(report)).status(), 403);
    await page.getByRole("button", { name: "Выйти" }).click();
    await page.getByRole("link", { name: "Вход" }).waitFor();

    await signIn(page, "demo-admin", password);
    const before = await (await page.request.get(report)).json();
    await page.getByRole("button", { name: "Выйти" }).click();
    await page.getByRole("link", { name: "Вход" }).waitFor();
    await context.route("https://example.com/", route => route.fulfill({ body: "Organizer" }));

    const observe = async (event, act) => {
      const received = page.waitForResponse(response => response.url().endsWith("/analytics/events")
        && response.request().postDataJSON().event === event);
      await act();
      const response = await received;
      assert.equal(response.status(), 204);
      assert.deepEqual(response.request().postDataJSON(), { event });
      assert.equal(await response.request().headerValue("cookie"), null);
      assert.equal(await response.request().headerValue("referer"), null);
    };
    const path = "/api/v1/analytics/events";
    assert.equal((await page.request.post(path, { data: { event: "search" } })).status(), 403);
    assert.equal((await page.request.post(path, {
      headers: { Origin: origin.origin }, data: { event: "search", search: "лишнее поле" },
    })).status(), 422);

    await page.getByRole("searchbox").fill("эндодонтия");
    await page.getByRole("button", { name: "Найти", exact: true }).click();
    await page.getByRole("link", { name: "Поиск · эндодонтия ×", exact: true }).waitFor();
    await page.getByRole("button", { name: "Отклонить аналитику" }).click();
    await page.reload();
    await page.getByText("Аналитика выключена", { exact: true }).waitFor();
    await page.getByRole("link", { name: "Каталог курсов", exact: true }).click();
    await page.getByRole("button", { name: "Настройки аналитики" }).click();
    await page.getByRole("button", { name: "Разрешить аналитику" }).click();

    await page.getByRole("searchbox").fill("эндодонтия");
    await observe("search", () => page.getByRole("button", { name: "Найти", exact: true }).click());
    await page.getByRole("link", { name: "Поиск · эндодонтия ×", exact: true }).waitFor();
    await observe("course_open", () => page.getByRole("heading", { name: "Эндодонтия с нуля", exact: true })
      .getByRole("link").click());
    const opened = context.waitForEvent("page");
    await observe("organizer_click", () => page.getByRole("link", { name: "К организатору" }).click());
    await (await opened).close();

    await page.getByRole("button", { name: "Настройки аналитики" }).click();
    await page.getByRole("button", { name: "Отклонить аналитику" }).click();
    await page.reload();
    await page.getByText("Аналитика выключена", { exact: true }).waitFor();
    await page.getByRole("heading", { name: "Программа курса" }).waitFor();

    await signIn(page, "demo-admin", password);
    await page.getByRole("heading", { name: "Аналитика каталога" }).waitFor();
    for (const event of ["search", "course_open", "organizer_click"]) {
      const metric = page.locator('[data-metric="' + event + '"]');
      await metric.waitFor();
      assert.equal(Number((await metric.innerText()).replace(/\s/g, "")), before[event] + 1);
    }
  });

test("Учебная покупка предлагает регистрацию после выбора курса", { skip: Boolean(video), timeout: 40000 }, async t => {
  const context = await browserFixture(t);
  const page = await context.newPage();
  await page.goto(origin + "#login");
  await page.getByRole("heading", { name: "Вход", exact: true }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Зарегистрироваться" }).count(), 0);
  await page.getByRole("link", { name: "Каталог курсов", exact: true }).click();
  await page.getByRole("link", { name: "Эндодонтия с нуля", exact: true }).click();
  await page.getByRole("link", { name: "Купить курс", exact: true }).click();
  await page.getByRole("heading", { name: "Создать учебный аккаунт" }).waitFor();
  assert.equal(await page.getByRole("link", { name: /Продолжить у организатора/ }).count(), 0);
  const passwordForBuyer = randomUUID();
  await page.getByLabel("Пароль для нового аккаунта").fill(passwordForBuyer);
  await page.getByRole("checkbox", { name: "Даю согласие на обработку данных учебного аккаунта" }).check();
  const registered = page.waitForResponse(response => response.url().endsWith("/auth/register"));
  await page.getByRole("button", { name: "Зарегистрироваться" }).click();
  const result = await registered;
  assert.equal(result.status(), 201);
  const buyer = await result.json();
  assert.equal(buyer.session.role, "buyer");
  await page.getByRole("link", { name: /Продолжить у организатора/ }).waitFor();
  assert.equal((await page.request.get("/api/v1/admin/analytics")).status(), 403);
  assert.equal((await page.request.get("/api/v1/organizer/courses")).status(), 403);
  await page.getByRole("button", { name: "Выйти", exact: true }).click();
  await page.getByRole("link", { name: "Вход", exact: true }).click();
  await page.getByLabel("Логин", { exact: true }).fill(buyer.login);
  await page.getByLabel("Пароль", { exact: true }).fill(passwordForBuyer);
  await page.getByRole("button", { name: "Войти", exact: true }).click();
  await page.getByRole("button", { name: "Выйти", exact: true }).waitFor();
  assert.equal((await (await page.request.get("/api/v1/auth/session")).json()).role, "buyer");
});
