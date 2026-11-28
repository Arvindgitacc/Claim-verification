const tabSample = document.getElementById("tab-sample");
const tabUpload = document.getElementById("tab-upload");
const paneSample = document.getElementById("pane-sample");
const paneUpload = document.getElementById("pane-upload");
const runSample = document.getElementById("run-sample");
const statusEl = document.getElementById("status");
const findingsEl = document.getElementById("findings");
const emptyEl = document.getElementById("empty");
const countsEl = document.getElementById("counts");

function setMode(upload) {
  tabSample.classList.toggle("is-on", !upload);
  tabUpload.classList.toggle("is-on", upload);
  tabSample.setAttribute("aria-selected", String(!upload));
  tabUpload.setAttribute("aria-selected", String(upload));
  paneSample.classList.toggle("is-hidden", upload);
  paneUpload.classList.toggle("is-hidden", !upload);
  paneUpload.hidden = !upload;
}

tabSample.addEventListener("click", () => setMode(false));
tabUpload.addEventListener("click", () => setMode(true));

function setBusy(busy, message) {
  runSample.disabled = busy;
  paneUpload.querySelector("[type=submit]").disabled = busy;
  statusEl.textContent = message || "";
  statusEl.classList.toggle("is-error", false);
}

function fail(message) {
  statusEl.textContent = message;
  statusEl.classList.add("is-error");
  runSample.disabled = false;
  paneUpload.querySelector("[type=submit]").disabled = false;
}

function label(finding) {
  return finding.replace(/_/g, " ");
}

function render(data) {
  const items = data.findings || [];
  findingsEl.replaceChildren();
  emptyEl.hidden = items.length > 0;
  const tally = { match: 0, conflict: 0, not_settled: 0, not_checkable: 0 };
  items.forEach((item, i) => {
    tally[item.finding] = (tally[item.finding] || 0) + 1;
    const li = document.createElement("li");
    li.className = "finding";

    const meta = document.createElement("div");
    meta.className = "meta";
    const n = document.createElement("span");
    n.className = "n";
    n.textContent = "Claim " + (i + 1);
    const badge = document.createElement("span");
    badge.className = "badge " + item.finding;
    badge.textContent = label(item.finding);
    meta.append(n, badge);

    const claim = document.createElement("p");
    claim.className = "claim";
    claim.textContent = item.claim;

    li.append(meta, claim);
    if (item.cite) {
      const cite = document.createElement("p");
      cite.className = "cite";
      cite.textContent = item.cite.file + " · row " + item.cite.row;
      li.append(cite);
    }
    if (item.quote) {
      const q = document.createElement("pre");
      q.className = "quote";
      q.textContent = item.quote;
      li.append(q);
    }
    findingsEl.append(li);
  });

  const order = ["match", "conflict", "not_settled", "not_checkable"];
  countsEl.replaceChildren();
  if (items.length) {
    countsEl.hidden = false;
    order.forEach((k) => {
      if (!tally[k]) return;
      const s = document.createElement("span");
      s.className = "badge " + k;
      s.textContent = tally[k] + " " + label(k);
      countsEl.append(s);
    });
  } else {
    countsEl.hidden = true;
  }
}

async function post(url, body) {
  setBusy(true, "Checking claims…");
  const res = await fetch(url, { method: "POST", body });
  let data;
  try {
    data = await res.json();
  } catch {
    fail("The server did not return JSON.");
    return;
  }
  if (!res.ok) {
    fail(data.error || "Check failed.");
    return;
  }
  render(data);
  setBusy(false, itemsMessage(data.findings || []));
}

function itemsMessage(items) {
  return items.length + " finding" + (items.length === 1 ? "" : "s") + ".";
}

runSample.addEventListener("click", () => {
  post("/api/run-sample").catch(() => fail("Could not reach the local server."));
});

paneUpload.addEventListener("submit", (e) => {
  e.preventDefault();
  const fd = new FormData(paneUpload);
  post("/api/run", fd).catch(() => fail("Could not reach the local server."));
});
