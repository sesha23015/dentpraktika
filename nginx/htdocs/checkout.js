import { el, box, link, field, input, button, price, message, externalLink, handleForm } from "./ui.js";
import { loginView } from "./cabinet.js?v=checkout";
import { recordEvent } from "./analytics.js?v=checkout";

export async function checkoutView({ api, id, session, setSession }) {
  const course = await api("/courses/" + id);
  const organizer = externalLink(course.external_url);
  if (organizer) {
    organizer.textContent = "Продолжить у организатора ↗";
    organizer.addEventListener("click", () => recordEvent("organizer_click"));
  }
  const back = link("← К карточке курса", "#course/" + id, "trail");
  const summary = box("panel stack", el("h1", {}, course.title), el("strong", {}, price(course.price_rub)),
    el("p", {}, organizer?.hostname === "example.com"
      ? "Учебная карточка. Реальная запись и списание денег недоступны."
      : "Запись и оплата проходят на сайте организатора."));

  if (session) return [back, summary, box("checkout-action", organizer || message("Ссылка организатора недоступна.", true))];

  const form = el("form", { class: "panel stack checkout-registration" },
    el("h2", {}, "Создать учебный аккаунт"),
    el("p", {}, "Логин выдаст сайт. Используйте отдельный пароль для демо, без личных данных."),
    field("Пароль для нового аккаунта", input("password", "", { type: "password", autocomplete: "new-password",
      required: true, minlength: 12, maxlength: 128 }), "От 12 символов"),
    el("a", { href: "/privacy.html#account-consent", target: "_blank", rel: "noopener" }, "Согласие на обработку данных аккаунта ↗"),
    el("label", { class: "check" }, input("consent", "yes", { type: "checkbox", required: true }),
      "Даю согласие на обработку данных учебного аккаунта"),
    box("form-feedback"), button("Зарегистрироваться"));

  const access = box("checkout-access stack", loginView({ api, setSession, checkoutId: id }), form);
  handleForm(form, async data => {
    const result = await api("/auth/register", { method: "POST", body: {
      course_id: Number(id), password: data.get("password"), consent: data.get("consent") === "yes", consent_version: "demo-v1",
    } });
    setSession(result.session);
    access.replaceChildren(box("panel stack", el("h2", {}, "Аккаунт создан"),
      el("p", {}, "Сохраните логин для следующего входа: ", el("strong", {}, result.login)), organizer));
  });
  return [back, summary, access];
}
