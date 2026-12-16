const byId = id => document.getElementById(id);
const editor = byId("editor");
const desktop = matchMedia("(min-width: 700px)");
const views = ["activity"];
const reads = new Map();
let currency;
let currencyExponent;
let names;
let records = [];
let recordsStatus = "Loading records...";
let selection = new Map();
let historyDay;
let currentPlan;

function element(tag, className, ...children) {
  const node = document.createElement(tag);
  node.className = className;
  node.append(...children);
  return node;
}

async function request(path, {method = "GET", body, signal} = {}) {
  const response = await fetch(`api/${path}`, {
    method,
    signal,
    cache: "no-store",
    headers: body && {"Content-Type": "application/json"},
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    const error = new Error(data?.error || response.statusText);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

function money(amount) {
  // Let Intl scale the exact decimal string to avoid rounding large amounts.
  return currency.format(`${amount}e-${currencyExponent}`);
}

function parseAmount(input) {
  if (!input.validity.valid || /e/i.test(input.value)) return null;
  // Assemble the integer digits before converting to a JavaScript number.
  const [whole, fraction = ""] = input.value.split(".");
  const digits = fraction.replace(/0+$/, "");
  if (digits.length > currencyExponent) return null;
  const amount = Number(whole + digits.padEnd(currencyExponent, "0"));
  return Number.isSafeInteger(amount) && amount > 0 ? amount : null;
}

// Historical records can reference users no longer in the active roster.
function nameOf(id) {
  return names.get(id) ?? id;
}

function initials(id) {
  // Use first and last initials, or the first two letters of a single name.
  const words = nameOf(id).trim().split(/\s+/);
  const first = Array.from(words[0]);
  const letters = words.length === 1
    ? first.slice(0, 2).join("")
    : first[0] + Array.from(words.at(-1))[0];
  const badge = element("span", "initials", letters.toUpperCase());
  badge.ariaHidden = "true";
  return badge;
}

function detail(title, description) {
  return element("span", "detail",
    element("span", "note", title),
    element("span", "muted", description),
  );
}

function layoutBalances() {
  const open = views.at(-1) === "balances";
  byId("balances").hidden = desktop.matches ? byId("group").hidden : !open;
  byId("group").ariaExpanded = String(open);
}

function layoutOverview() {
  const view = views.at(-1);
  byId("activity").hidden = view !== "activity";
  editor.hidden = view !== "editor";
  layoutBalances();
  if (view === "activity") renderRecords(false);
}

function showView() {
  closeConfirmation();
  const history = views.at(-1) === "history";
  byId("overview").hidden = history;
  byId("history").hidden = !history;
  layoutOverview();
  if (history) {
    renderRecords(true);
    updateSelection();
  }
}

function openView(view) {
  // Both header actions return to the same overview or history view.
  const current = views.at(-1);
  if (current === "balances" || current === "editor") views.pop();
  views.push(view);
  showView();
  refreshView();
  if (view === "editor") {
    byId("amount").focus();
  } else {
    byId(view).querySelector("button")?.focus();
  }
}

function closeView() {
  const previous = views.pop();
  showView();
  refreshView();
  const trigger = {history: "view-all", balances: "group", editor: "new"};
  byId(trigger[previous]).focus();
}

function toggleBalances() {
  if (views.at(-1) === "balances") {
    closeView();
  } else {
    openView("balances");
  }
}

function closeConfirmation() {
  const open = byId("transfers").querySelector(".confirm:not([hidden])");
  if (open) {
    open.hidden = true;
    open.parentElement.querySelector(".ask").ariaExpanded = "false";
  }
}

function transferRow({from, to, amount}, index, expectedBalances) {
  const row = byId("transfer").content.firstElementChild.cloneNode(true);
  const pair = row.querySelector(".pair");
  const person = id => element("span", "cluster", initials(id), nameOf(id));
  pair.prepend(person(from));
  pair.append(person(to));
  row.querySelector(".value").textContent = money(amount);

  const ask = row.querySelector(".ask");
  const confirm = row.querySelector(".confirm");
  const cancel = row.querySelector(".cancel");
  const payment = `${nameOf(from)} paid ${nameOf(to)} ${money(amount)}`;
  if (!names.has(from) || !names.has(to)) {
    // The records endpoint accepts only active users.
    ask.replaceWith(element("span", "muted", "Inactive user"));
    return row;
  }
  confirm.id = `confirm-${index}`;
  ask.setAttribute("aria-controls", confirm.id);
  ask.ariaLabel =
    `Mark paid, ${nameOf(from)} to ${nameOf(to)}, ${money(amount)}`;
  function toggle() {
    const opening = confirm.hidden;
    closeConfirmation();
    confirm.hidden = !opening;
    ask.ariaExpanded = String(opening);
    (confirm.hidden ? ask : cancel).focus();
  }
  ask.onclick = cancel.onclick = toggle;
  confirm.querySelector("strong").textContent = `Has ${payment}?`;
  confirm.querySelector("button.solid").onclick = () => {
    createRecords({
      type: "PAYMENT",
      lender: from,
      borrowers: [to],
      amount,
      remarks: "Settlement",
      expected_balances: expectedBalances,
    }, payment + ".");
  };
  return row;
}

function updateSummary(summary, status) {
  // Keep an open confirmation intact if the plan is still current.
  if (summary && JSON.stringify(summary) === JSON.stringify(currentPlan)) {
    return;
  }
  currentPlan = summary;
  renderSummary(summary, status);
}

function renderSummary(summary, status) {
  byId("summary-status").hidden = !!summary;
  byId("bill").hidden = !summary;
  byId("plan").hidden = !summary?.length;
  byId("settled").hidden = summary?.length !== 0;
  if (!summary) {
    byId("summary-status").textContent = byId("people").textContent = status;
    byId("transfers").replaceChildren();
    byId("group").hidden = true;
    layoutBalances();
    return;
  }

  // The settlement plan already accounts for all active debts and payments.
  const balances = new Map(Array.from(names.keys(), id => [id, 0]));
  let total = 0;
  for (const {from, to, amount} of summary) {
    balances.set(from, (balances.get(from) ?? 0) - amount);
    balances.set(to, (balances.get(to) ?? 0) + amount);
    total += amount;
  }
  const count = summary.length;
  byId("total").textContent = money(total);
  byId("remaining").textContent = count === 0 ? "All settled" :
    `${count} transfer${count === 1 ? "" : "s"} remaining`;
  // Each confirmation must use the balances that produced its own row.
  const expected = Object.fromEntries(balances);
  byId("transfers").replaceChildren(
    ...summary.map((item, index) => transferRow(item, index, expected)),
  );

  byId("count").textContent =
    `${balances.size} ${balances.size === 1 ? "person" : "people"}`;
  byId("group").hidden = !balances.size;
  layoutBalances();
  const people = byId("people");
  people.replaceChildren();
  for (const [id, net] of balances) {
    const status = net > 0 ? "Gets back" : net < 0 ? "Owes" : "Settled";
    people.append(element("div", "entry",
      initials(id), detail(nameOf(id), status),
      element("span", "value", money(Math.abs(net))),
    ));
  }
}

function recordIcon(type) {
  const ns = "http://www.w3.org/2000/svg";
  const icon = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", "#" + type.toLowerCase());
  icon.setAttribute("role", "img");
  icon.setAttribute("aria-label", type);
  icon.append(use);
  return icon;
}

function recordRow(record, date, full) {
  const payment = record.type === "PAYMENT";
  const type = payment ? "Payment" : "Expense";
  const verb = payment ? "paid" : "paid for";
  const who = `${nameOf(record.lender)} ${verb} ${nameOf(record.borrower)}`;
  const title = record.remarks || type;
  const status = record.active ? "" : " (canceled)";
  const info = detail(title, who + status);
  const row = element(full ? "label" : "div", "entry");
  row.classList.toggle("canceled", !record.active);
  if (full) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = record.id;
    box.dataset.active = record.active;
    box.checked = selection.get(box.value) === box.dataset.active;
    row.append(box);

    const time = element("time", "muted", date.toLocaleTimeString());
    time.dateTime = record.created_at;
    info.querySelector(".note").append(time);
  }
  const amount = element("span", "value", money(record.amount));
  row.append(recordIcon(type), info, amount);
  return row;
}

function renderRecords(full) {
  const list = byId(full ? "records" : "recent");
  list.replaceChildren();
  if (recordsStatus || !records.length) {
    list.append(element("p", "muted", recordsStatus || "No records yet."));
    return;
  }

  const today = new Date();
  if (full) historyDay = today.toDateString();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);

  // Allow 50px per two-line entry to bound the initial batch. Measure it
  // once to account for date headings and longer descriptions.
  const minimum = 5;
  const limit = desktop.matches
    ? Math.max(minimum, Math.ceil(window.innerHeight / 50)) : minimum;
  let lastDay;
  for (const record of full ? records : records.slice(0, limit)) {
    const date = new Date(record.created_at);
    const day = date.toDateString();
    if (day !== lastDay) {
      const heading = day === today.toDateString() ? "Today" :
        day === yesterday.toDateString() ? "Yesterday" :
        date.toLocaleDateString(undefined, {dateStyle: "medium"});
      list.append(element("h3", "", heading));
      lastDay = day;
    }
    list.append(recordRow(record, date, full));
  }

  if (!full && desktop.matches && records.length > minimum) {
    const rows = list.querySelectorAll(".entry");
    // Reserve the bottom padding of main, even when the page is scrolled.
    const bottom = window.innerHeight - window.scrollY - 32;
    let count = rows.length;
    while (count > minimum &&
           rows[count - 1].getBoundingClientRect().bottom > bottom) {
      count--;
    }
    // Remove the entire tail, including any now-empty date heading.
    while (list.lastChild !== rows[count - 1]) list.lastChild.remove();
  }
}

function selectedRecords() {
  return Array.from(byId("records").querySelectorAll("input:checked"));
}

function updateSelection() {
  const selected = selectedRecords();
  // Loading and error messages temporarily replace all the checkboxes.
  // Retain the intended action until we can compare it with fresh statuses.
  if (!recordsStatus) {
    selection = new Map(selected.map(box => [box.value, box.dataset.active]));
  }
  const active = selected[0]?.dataset.active;
  for (const box of byId("records").querySelectorAll("input")) {
    box.disabled = !!selected.length && box.dataset.active !== active;
  }
  byId("clear").hidden = byId("change").hidden = !selected.length;
  byId("selection").textContent = selected.length
    ? `${selected.length} selected`
    : "Select records to cancel or restore.";
  byId("change").textContent =
    active === "true" ? "Cancel selected" : "Restore selected";
}

function updateUsers(users, status) {
  const warning = byId("roster-status");
  warning.textContent = status || (users?.length < 2
    ? "At least two active users are needed to add records." : "");
  warning.hidden = !warning.textContent;
  if (!users) return;
  if (names?.size === users.length &&
      users.every(user => names.get(user.id) === user.name)) {
    return;
  }

  names = new Map(users.map(user => [user.id, user.name]));
  byId("new").disabled = names.size < 2;
  for (const group of ["payer", "members", "recipients"]) {
    const choices = byId(group);
    const checked = new Set(Array.from(
      choices.querySelectorAll("input:checked"), input => input.value,
    ));
    choices.replaceChildren();
    for (const [id, name] of names) {
      const input = document.createElement("input");
      input.type = group === "payer" ? "radio" : "checkbox";
      input.name = group === "payer" ? "lender" : "borrowers";
      input.ariaLabel = name;
      input.value = id;
      input.checked = checked.has(id);
      const text = element("span", "", name);
      choices.append(element("label", "", input, text));
    }
  }
  updatePreview();
  // Names and eligibility can change without a change in balances or IDs.
  if (currentPlan) renderSummary(currentPlan);
  showView();
}

function updatePreview() {
  const payment = editor.elements.type.value === "PAYMENT";
  byId("split").hidden = byId("split").disabled = payment;
  byId("send").hidden = byId("send").disabled = !payment;
  byId("payer-label").textContent = payment ? "Sent by" : "Paid by";
  byId("remarks").placeholder = payment ? "Payment" : "Dinner";
  byId("save").textContent = payment ? "Record payment" : "Add expense";
  byId("save").disabled = true;

  const data = new FormData(editor);
  const lender = data.get("lender");
  const borrowers = data.getAll("borrowers");
  const others = borrowers.filter(id => id !== lender);
  const amount = parseAmount(byId("amount"));
  const preview = byId("preview");
  if (lender === null) {
    preview.textContent = payment ? "Choose who sent the payment." :
      "Choose who covered the expense.";
  } else if (!others.length) {
    preview.textContent = payment
      ? "Choose a recipient other than the sender."
      : "Include at least one person besides the payer.";
  } else if (amount === null) {
    preview.textContent = currencyExponent === 0
      ? "Enter a positive whole number."
      : `Enter a positive total with up to ${currencyExponent} decimal places.`;
  } else {
    // As on the server, the payer can count toward the split but never
    // creates a record against themselves. Round up to a whole minor unit.
    const count = borrowers.length;
    const share = money(Math.ceil(amount / count));
    const payer = nameOf(lender);
    const list = new Intl.ListFormat("en").format(others.map(nameOf));
    const each = others.length > 1 ? " each" : "";
    const verb = others.length > 1 ? "owe" : "owes";
    preview.replaceChildren();
    if (count > 1) {
      const rounding = amount % count ? " (rounded up)" : "";
      preview.append(element("strong", "", `${share} per person${rounding}`));
    }
    preview.append(payment
      ? `${payer} paid ${list} ${share}${each}.`
      : `${list} ${verb} ${payer} ${share}${each}.`);
    byId("save").disabled = false;
    return {
      type: data.get("type"), lender, borrowers, amount,
      remarks: data.get("remarks"),
    };
  }
}

function updateRecords(rows, status) {
  const latest = rows?.reverse() ?? [];
  const view = views.at(-1);
  // Keep the focused checkbox in place while revalidating history.
  // Only the active flag can change on an existing record.
  if (view === "history" && rows && !recordsStatus &&
      historyDay === new Date().toDateString() &&
      latest.length === records.length && latest.every((row, i) =>
        row.id === records[i].id && row.active === records[i].active)) {
    return;
  }
  records = latest;
  recordsStatus = rows ? "" : status;
  if (view === "history") {
    renderRecords(true);
    updateSelection();
  } else if (view === "activity") {
    renderRecords(false);
  }
}

async function reload(path, render) {
  // A slow read started before a write must not replace its newer result.
  reads.get(path)?.abort();
  const controller = new AbortController();
  reads.set(path, controller);
  const {signal} = controller;
  let data;
  try {
    data = await request(path, {signal});
  } catch {
    if (!signal.aborted) {
      render(null, `Could not load ${path}. Reload to retry.`);
    }
    return;
  }
  if (!signal.aborted) render(data[path]);
}

function refreshView({initial = false, afterWrite = false} = {}) {
  const view = views.at(-1);
  if (!initial) reload("users", updateUsers);
  if (afterWrite || view === "activity" || view === "history") {
    reload("records", updateRecords);
  }
  if (afterWrite || view === "activity" || view === "balances" ||
      (view === "editor" && desktop.matches)) {
    reload("summary", updateSummary);
  }
}

function refreshAfterWrite() {
  // Retire stale actions immediately. A slow or unavailable plan must not
  // prevent editing records, checking history, or undoing the last write.
  recordsStatus = "Loading records...";
  updateSummary(null, "Loading balances...");
  showView();
  refreshView({afterWrite: true});
}

function showError(message) {
  byId("error").textContent = message;
  byId("error").hidden = false;
  byId("error").scrollIntoView({block: "nearest"});
}

async function save(write) {
  // Serialize writes, but let the two views refresh independently.
  document.body.inert = true;
  byId("error").hidden = true;
  let result;
  try {
    result = await write();
  } catch (error) {
    if (error.status === 409) refreshAfterWrite();
    showError(`Could not save changes: ${error.message}`);
    return;
  } finally {
    document.body.inert = false;
  }
  byId("message").textContent = result.message;
  byId("notice").hidden = false;
  byId("undo").hidden = !result.undo;
  byId("undo").onclick = result.undo ?? null;
  refreshAfterWrite();
  byId("notice").scrollIntoView({block: "nearest"});
}

function setActive(ids, active, undo = false) {
  return save(async () => {
    const {changed_ids: changed} = await request("records/status", {
      method: "PATCH", body: {ids, active},
    });
    // A concurrent edit may already have applied part or all of the batch.
    if (!changed.length) return {message: "No records changed."};
    if (undo) return {message: "Change undone."};
    const count = changed.length;
    const status = active ? "restored" : "canceled";
    return {
      message: `${count} record${count === 1 ? "" : "s"} ${status}.`,
      undo: () => setActive(changed, !active, true),
    };
  });
}

function createRecords(body, message, fromEditor = false) {
  return save(async () => {
    const result = await request("records", {method: "POST", body});
    if (fromEditor) {
      editor.reset();
      updatePreview();
      views.pop();
    }
    const ids = result.records.map(record => record.id);
    return {message, undo: () => setActive(ids, false, true)};
  });
}

byId("new").onclick = () => openView("editor");
byId("group").onclick = toggleBalances;
byId("explain").onclick = () => {
  const text = byId("explanation");
  text.hidden = !text.hidden;
  byId("explain").ariaExpanded = String(!text.hidden);
};
window.addEventListener("resize", () => {
  if (byId("overview").hidden) return;
  // Balances are part of the desktop overview.
  if (desktop.matches && views.at(-1) === "balances") {
    views.pop();
    showView();
  } else {
    layoutOverview();
  }
});
byId("view-all").onclick = () => openView("history");
for (const button of document.querySelectorAll(".close")) {
  button.onclick = closeView;
}
byId("dismiss").onclick = () => {
  byId("notice").hidden = true;
  if (!byId("overview").hidden) layoutOverview();
};
byId("records").onchange = updateSelection;
byId("clear").onclick = () => {
  for (const box of selectedRecords()) box.checked = false;
  updateSelection();
};
byId("change").onclick = () => {
  const selected = selectedRecords();
  const ids = selected.map(box => Number(box.value));
  setActive(ids, selected[0].dataset.active !== "true");
};
editor.oninput = updatePreview;
editor.onsubmit = event => {
  event.preventDefault();
  const body = updatePreview();
  if (body) {
    const message = body.type === "DEBT"
      ? "Expense added." : "Payment recorded.";
    createRecords(body, message, true);
  }
};

async function start() {
  try {
    const [config, roster] = await Promise.all([
      request("config"), request("users"),
    ]);
    currencyExponent = config.currency_exponent;
    currency = new Intl.NumberFormat(navigator.language, {
      style: "currency",
      currency: config.currency,
      currencyDisplay: "narrowSymbol",
      minimumFractionDigits: currencyExponent,
      maximumFractionDigits: currencyExponent,
    });
    const input = byId("amount");
    input.min = input.step = String(1 / 10 ** currencyExponent);
    input.placeholder = (0).toFixed(currencyExponent);
    input.inputMode = currencyExponent === 0 ? "numeric" : "decimal";
    byId("currency").textContent = byId("unit").textContent =
      byId("history-unit").textContent = config.currency;
    updateUsers(roster.users);
    refreshView({initial: true});
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !document.body.inert) refreshView();
    });
  } catch (error) {
    showError(`Could not load the ledger: ${error.message}. Reload to retry.`);
  } finally {
    byId("loading").hidden = true;
  }
}

start();
