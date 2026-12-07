"use strict";

(() => {
  const panel = element("webhook-panel");
  const list = element("webhook-list");
  const form = element("webhook-add");
  const events = element("webhook-events");
  const status = element("webhook-status");
  const labels = {
    mention: "Mention",
    task_assigned: "Task assigned to me",
    goal_submitted: "Goal submitted",
    goal_directed: "Goal directed",
    review_requested: "Review requested",
    issue_assigned: "Project issue assigned",
    direction_requested: "Direction requested from me",
    direction_answered: "My direction request answered",
  };
  const providers = {discord: "Discord", slack: "Slack", https: "HTTPS"};

  function eventFields(container, selected = []) {
    for (const [key, text] of Object.entries(labels)) {
      const label = add(container, "label", undefined, "inline-check");
      const input = add(label, "input");
      input.type = "checkbox";
      input.name = "events";
      input.value = key;
      input.checked = selected.includes(key);
      label.append(document.createTextNode(text));
    }
  }

  async function modify(data, message) {
    status.textContent = "";
    const response = await api("webhooks", data);
    render(response.webhooks);
    status.textContent = message;
  }

  function row(webhook) {
    const item = document.createElement("li");
    add(item, "h3", `Webhook #${webhook.id} · ${providers[webhook.provider]}`);
    add(item, "p", webhook.destination);
    const delivery = webhook.last_delivery ? `Last delivered ${formatTimestamp(webhook.last_delivery * 1000)}.` : "";
    const failure = webhook.failures ? `Consecutive delivery failures: ${webhook.failures}.` : "";
    add(item, "p", [webhook.enabled ? "Enabled." : "Disabled.", failure, delivery].filter(Boolean).join(" "));
    const settings = add(item, "form");
    const choices = add(settings, "fieldset");
    add(choices, "legend", "Events");
    eventFields(choices, webhook.events);
    const controls = add(settings, "div", undefined, "account-actions");
    add(controls, "button", "Save events").type = "submit";
    const toggle = add(controls, "button", webhook.enabled ? "Disable" : "Enable", "secondary");
    const test = add(controls, "button", "Send test", "secondary");
    const remove = add(controls, "button", "Remove", "secondary");
    const fields = {id: webhook.id, revision: webhook.revision};
    toggle.type = test.type = remove.type = "button";
    test.disabled = !webhook.enabled;
    settings.addEventListener("submit", event => {
      event.preventDefault();
      modify({...fields, action: "edit", events: new FormData(settings).getAll("events")}, "Events saved.")
        .catch(error => { status.textContent = error.message; });
    });
    toggle.addEventListener("click", () => {
      modify({...fields, action: "edit", enabled: !webhook.enabled}, webhook.enabled ? "Webhook disabled." : "Webhook enabled.")
        .catch(error => { status.textContent = error.message; });
    });
    test.addEventListener("click", () => {
      modify({...fields, action: "test"}, "Test queued. Reopen this section to refresh delivery status.")
        .catch(error => { status.textContent = error.message; });
    });
    const confirm = add(item, "dialog");
    const title = add(confirm, "h3", "Remove this notification webhook?");
    title.id = `webhook-remove-${webhook.id}`;
    confirm.setAttribute("aria-labelledby", title.id);
    const confirmation = add(confirm, "form");
    confirmation.method = "dialog";
    const buttons = add(confirmation, "div", undefined, "account-actions");
    const cancel = add(buttons, "button", "Cancel", "secondary");
    cancel.value = "cancel";
    cancel.autofocus = true;
    add(buttons, "button", "Remove webhook").value = "remove";
    remove.addEventListener("click", () => confirm.showModal());
    confirm.addEventListener("close", () => {
      if (confirm.returnValue === "remove") {
        modify({...fields, action: "remove"}, "Webhook removed.")
          .catch(error => { status.textContent = error.message; });
      }
      confirm.returnValue = "";
    });
    return item;
  }

  function render(webhooks) {
    list.replaceChildren(...webhooks.map(row));
    form.hidden = webhooks.length >= 3;
  }

  eventFields(events);
  panel.addEventListener("toggle", async () => {
    if (!panel.open) return;
    try {
      render((await api("webhooks")).webhooks);
    } catch (error) {
      status.textContent = error.message;
    }
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const values = new FormData(form);
    const submit = form.querySelector("button");
    submit.disabled = true;
    try {
      await modify({action: "create", url: values.get("url"), events: values.getAll("events")}, "Webhook added.");
      form.reset();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      submit.disabled = false;
    }
  });
})();
