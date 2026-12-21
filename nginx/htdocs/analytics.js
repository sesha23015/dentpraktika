import { el, box, button, link } from "./ui.js?v=russian";

const preferenceKey = "dentcourse.metrika-consent.v2";
let preference = null;
let counter;

try { preference = localStorage.getItem(preferenceKey); } catch { /* Storage is optional. */ }

const publicPage = () => {
  const route = location.hash.slice(1).split(/[/?]/, 1)[0] || "catalog";
  return route === "catalog" || route === "course" ? route : null;
};

function initializeCounter() {
  return counter ??= fetch("/metrika-config.json", { cache: "no-store" })
    .then(response => response.ok ? response.json() : null)
    .then(config => {
      const id = config?.counterId;
      if (!Number.isSafeInteger(id) || id < 1 ||
          (config.allowedOrigin && config.allowedOrigin !== location.origin) ||
          preference !== "allowed" || !publicPage()) {
        counter = undefined;
        return null;
      }
      window.ym ??= function () { (window.ym.a ??= []).push(arguments); };
      window.ym.l = Date.now();
      const script = el("script", { src: `https://mc.yandex.ru/metrika/tag.js?id=${id}`, async: true, referrerpolicy: "no-referrer" });
      document.head.append(script);
      window.ym(id, "init", { defer: true, clickmap: false, trackLinks: false, trackHash: false,
        webvisor: false, disableYtm: true, sendTitle: false });
      return id;
    }).catch(() => {
      counter = undefined;
      return null;
    });
}

function send(method, ...values) {
  if (preference !== "allowed" || !publicPage()) return;
  void initializeCounter().then(id => {
    if (id && preference === "allowed" && publicPage()) window.ym(id, method, ...values);
  });
}

export function trackPublicPage() {
  const page = publicPage();
  if (page) send("hit", `${location.origin}/#${page}`, { title: page === "course" ? "Карточка курса" : "Каталог", referer: "" });
}

export function recordGoal(goal) {
  send("reachGoal", goal);
}

export function mountAnalyticsSettings(container) {
  function choose(value) {
    const wasAllowed = preference === "allowed";
    preference = value;
    try { localStorage.setItem(preferenceKey, value); } catch { /* Keep the choice for this page. */ }
    render(false);
    container.querySelector("button").focus();
    if (wasAllowed && value === "denied" && counter) location.reload();
    else if (!wasAllowed && value === "allowed") trackPublicPage();
  }

  function render(open = preference !== "allowed" && preference !== "denied") {
    container.replaceChildren(open
      ? el("section", { class: "panel stack analytics-choice", "aria-labelledby": "metrika-title" },
        el("h2", { id: "metrika-title" }, "Яндекс Метрика"),
        el("p", {}, "Если разрешить аналитику, Яндекс Метрика получит сведения о посещениях и действиях в каталоге. Каталог работает при любом выборе."),
        link("Как обрабатываются данные", "/privacy.html"),
        box("actions", button("Разрешить аналитику", () => choose("allowed")),
          button("Отклонить", () => choose("denied"), "secondary")))
      : box("actions", button("Настройки аналитики", () => {
        render(true);
        container.querySelector("button").focus();
      }, "secondary")));
  }

  window.addEventListener("storage", event => {
    if (event.key !== preferenceKey && event.key !== null) return;
    const wasAllowed = preference === "allowed";
    preference = event.newValue;
    if (wasAllowed && preference !== "allowed" && counter) location.reload();
    else render();
  });
  render();
}
