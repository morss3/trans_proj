const editor = document.querySelector("#event");
const messages = document.querySelector("#messages");
function renderMessages() {
  if (!editor || !messages || !editor.elements.notification) return;
  messages.replaceChildren();
  const end = editor.elements.expected_end_time.value;
  const text = editor.elements.notification.value.trim() || editor.elements.reason.value.trim();
  for (const row of editor.querySelectorAll(".pair")) {
    const check = row.querySelector("[name=selected]");
    const transport = row.querySelector("select");
    const route = row.querySelector("[name=route]");
    const enabled = !check || check.checked;
    transport.required = route.required = enabled;
    if (!enabled) continue;
    const message = document.createElement("p");
    message.textContent = transport.selectedOptions[0].text + " №" + (route.value || "…") + ". " + text;
    if (end) message.textContent += " Ожидаемое окончание: " + end.slice(8,10) + "." + end.slice(5,7) + " " + end.slice(11,16) + " МСК.";
    messages.append(message);
  }
  if (!messages.childElementCount) messages.textContent = "Выберите хотя бы один маршрут.";
}
editor?.addEventListener("input", renderMessages);
renderMessages();

document.querySelector("#apply")?.addEventListener("click", () => {
  editor.elements.reason.value = document.querySelector("#correction").textContent;
  renderMessages();
});

const addRoute = document.querySelector("#add-route");
addRoute?.addEventListener("click", () => {
  const rows = [...editor.querySelectorAll(".pair")];
  if (rows.length >= 20) return;
  if (rows.length === 1) {
    const marker = document.createElement("input");
    marker.type = "hidden";
    marker.name = "batch";
    marker.value = "1";
    editor.append(marker);
    const label = document.createElement("label");
    label.className = "check";
    label.innerHTML = '<input type="checkbox" name="selected" value="0" checked> Включить';
    rows[0].prepend(label);
  }
  const row = rows[0].cloneNode(true);
  const check = row.querySelector("[name=selected]");
  check.value = rows.length;
  check.checked = true;
  row.querySelector("select").value = rows.at(-1).querySelector("select").value;
  const number = row.querySelector("[name=route]");
  number.value = "";
  rows.at(-1).after(row);
  number.focus();
  if (rows.length === 19) addRoute.disabled = true;
});
editor?.addEventListener("change", event => {
  if (event.target.name === "selected") {
    const row = event.target.closest(".pair");
    row.querySelector("select").required = row.querySelector("[name=route]").required = event.target.checked;
  }
});
editor?.addEventListener("submit", event => {
  if (event.submitter) {
    event.submitter.disabled = true;
    event.submitter.textContent = "Обрабатываем…";
  }
});

const streetInput = document.querySelector("#street");
const streetRoutes = document.querySelector("#street-routes");
let lastStreetQuery = 0;
streetInput?.addEventListener("blur", async () => {
  const street = streetInput.value.trim();
  const query = ++lastStreetQuery;
  streetRoutes.replaceChildren();
  if (!street) return;
  try {
    const response = await fetch(`/admin/api/street_routes?${new URLSearchParams({street})}`);
    if (!response.ok) throw new Error("Справочник недоступен");
    const result = await response.json();
    if (query !== lastStreetQuery || streetInput.value.trim() !== street) return;
    if (!result.street) {
      streetRoutes.textContent = "Справочник не нашёл эту улицу. Укажите маршрут вручную.";
      return;
    }
    streetInput.value = result.street;
    const title = document.createElement("p");
    title.textContent = "Маршруты на этой улице";
    streetRoutes.append(title);
    const first = editor.querySelector(".pair");
    const select = first.querySelector("select");
    const number = first.querySelector("[name=route]");
    for (const route of result.routes) {
      const option = [...select.options].find(item => item.value === route.transport);
      if (!option) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "secondary";
      button.textContent = `${option.textContent} №${route.route}`;
      button.addEventListener("click", () => {
        select.value = route.transport;
        number.value = route.route;
        select.dispatchEvent(new Event("change", {bubbles: true}));
      });
      streetRoutes.append(button);
      if (result.routes.length === 1 && !number.value && (!select.value || select.value === route.transport)) {
        select.value = route.transport;
        number.value = route.route;
      }
    }
  } catch {
    if (query === lastStreetQuery) streetRoutes.textContent = "Справочник улиц временно недоступен.";
  }
});
