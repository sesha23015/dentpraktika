import { el, box, link, button, message } from "./ui.js";
import { catalogView, courseView } from "./catalog.js?v=checkout";
import { loginView, organizerView, editorView, adminView } from "./cabinet.js?v=checkout";
import { checkoutView } from "./checkout.js";
import { mountAnalyticsSettings, recordEvent } from "./analytics.js?v=checkout";

const main = document.querySelector("#app");
const navigation = document.querySelector("#navigation");
const views = { catalog: catalogView, course: courseView, login: loginView,
  cabinet: organizerView, edit: editorView, admin: adminView, buy: checkoutView };
const permissions = { cabinet: "organizer", edit: "organizer", admin: "admin" };
let session = null;
let renderId = 0;

async function api(path, { method = "GET", body } = {}) {
  const headers = { Accept: "application/json" };
  if (method !== "GET" && session) headers["X-CSRF-Token"] = session.csrf_token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch("/api/v1" + path, { method, headers, body: JSON.stringify(body), credentials: "same-origin" });
  } catch {
    throw new Error("Сервис временно недоступен. Проверьте соединение и повторите попытку.");
  }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => null);
  if (!response.ok || data === null) {
    const error = new Error(data?.error?.message || "Сервис временно недоступен. Повторите попытку.");
    error.status = response.status;
    error.code = data?.error?.code;
    if (error.status === 401 && session && path !== "/auth/login") {
      setSession(null);
      if (permissions[location.hash.split(/[/?]/)[0].slice(1)]) location.hash = "#login";
    }
    throw error;
  }
  return data;
}

function setSession(value) {
  session = value;
  const items = [link("Каталог курсов", "#catalog", "home-label")];
  if (session) {
    const isAdmin = session.role === "admin";
    if (session.role !== "buyer") items.push(link(isAdmin ? "Администрирование" : "Кабинет организатора", isAdmin ? "#admin" : "#cabinet"));
    items.push(button("Выйти", async event => {
      const clicked = event.currentTarget;
      clicked.disabled = true;
      try {
        await api("/auth/logout", { method: "POST" });
        setSession(null);
        location.hash = "#catalog";
      } catch (error) {
        main.prepend(message(error.message, true));
      } finally {
        clicked.disabled = false;
      }
    }, "secondary"));
  } else {
    items.push(link("Вход", "#login", "button secondary"));
  }
  navigation.replaceChildren(...items);
}

async function render() {
  const current = ++renderId;
  const [path, query] = location.hash.slice(1).split("?", 2);
  const [page = "catalog", rawId] = (path || "catalog").split("/");
  if (permissions[page] && permissions[page] !== session?.role) {
    location.hash = ({ admin: "#admin", organizer: "#cabinet", buyer: "#catalog" })[session?.role] || "#login";
    return;
  }
  if (page === "login" && session) {
    location.hash = ({ admin: "#admin", organizer: "#cabinet", buyer: "#catalog" })[session.role];
    return;
  }
  const id = /^[1-9][0-9]*$/.test(rawId ?? "") ? rawId : null;
  main.setAttribute("aria-busy", "true");
  main.replaceChildren(el("p", { class: "muted", role: "status" }, "Загрузка…"));
  try {
    if (!Object.hasOwn(views, page) || (["edit", "course", "buy"].includes(page) && !id)) throw new Error("Страница не найдена.");
    const content = await views[page]({ api, id, params: new URLSearchParams(query), setSession, session });
    if (current !== renderId) return;
    main.replaceChildren(...[content].flat());
    if (page === "course") recordEvent("course_open");
  } catch (error) {
    if (current !== renderId) return;
    main.replaceChildren(box("panel stack", message(error.message, true),
      box("actions", link("К каталогу", "#catalog", "button secondary"), button("Повторить", render, "secondary"))));
  } finally {
    if (current === renderId) {
      main.removeAttribute("aria-busy");
      main.focus({ preventScroll: true });
    }
  }
}

setSession(null);
mountAnalyticsSettings(document.querySelector("#analytics-settings"));
setSession(await api("/auth/session").catch(() => null));
window.addEventListener("hashchange", () => {
  window.scrollTo(0, 0);
  render();
});
await render();

