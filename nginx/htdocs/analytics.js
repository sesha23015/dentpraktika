import { el, box, button } from "./ui.js";

const preferenceKey = "dentpraktika.analytics.v2";
let preference = null;
try {
  preference = window.localStorage.getItem(preferenceKey);
} catch {
  // The catalog also works when browser storage is unavailable.
}

export function mountAnalyticsSettings(container) {
  const render = (open = preference === null) => {
    const choose = value => {
      preference = value;
      try {
        window.localStorage.setItem(preferenceKey, value);
      } catch {
        // Keep the choice for this page when durable storage is blocked.
      }
      render(false);
      container.querySelector("button").focus();
    };
    const status = preference === "allowed" ? "Аналитика включена" : "Аналитика выключена";
    container.replaceChildren(open
      ? el("section", { class: "panel consent-panel stack", "aria-labelledby": "consent-title" },
        el("h2", { id: "consent-title" }, "Аналитика каталога"),
        el("p", {}, "С вашего разрешения ДентПрактика считает поиски, открытия карточек и переходы к организаторам. В статистике хранятся дневные суммы. Поисковые фразы, данные аккаунта и аналитические cookies в счётчик не передаются."),
        el("a", { href: "/privacy.html#analytics-consent" }, "Обработка данных и согласие на аналитику"),
        el("details", {}, el("summary", {}, "Какие данные нужны сайту"),
          el("p", {}, "Поисковая фраза передаётся серверу для подбора курсов. В кабинетах используются логин, хеш пароля на сервере и cookie сеанса. Выбор об аналитике хранится в этом браузере. Его можно изменить внизу страницы.")),
        box("actions", button("Разрешить аналитику", () => choose("allowed")),
          button("Отклонить аналитику", () => choose("denied"), "secondary")))
      : box("consent-summary", el("a", { href: "/privacy.html" }, "Обработка данных"), el("span", {}, status), button("Настройки аналитики", () => {
        render(true);
        container.querySelector("button").focus();
      }, "secondary")));
  };
  render();
}

export function recordEvent(event) {
  if (preference !== "allowed") return;
  void fetch("/api/v1/analytics/events", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ event }),
    mode: "same-origin",
    credentials: "omit",
    referrerPolicy: "no-referrer",
    keepalive: true,
  }).catch(() => {
    // Analytics must not interrupt the catalog or external navigation.
  });
}
