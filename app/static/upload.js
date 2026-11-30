(function () {
  const form = document.getElementById("upload-form");
  if (!form || !window.tus) return;
  const matchId = form.dataset.match;
  const standalone = form.dataset.standalone === "1";  // one trimmed clip without a match (app/standalone.py)
  const input = document.getElementById("upload-files");
  const list = document.getElementById("upload-files-list");
  const box = document.getElementById("upload-progress");
  const template = document.getElementById("content-template");
  const notesTemplate = document.getElementById("notes-template");
  const canNotes = form.dataset.canNotes === "1" && !!notesTemplate;
  const MAX_CHARS = parseInt(form.dataset.notesChars || "20000", 10);
  const MAX_LINES = parseInt(form.dataset.notesLines || "300", 10);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const CHUNK = parseInt(form.dataset.chunkBytes || "", 10) || 50 * 1024 * 1024;  // smaller only in test mode (E2E)
  let busy = false, rows = [];

  const mb = (n) => (n / 1048576).toFixed(n >= 10485760 ? 0 : 1);
  const gb = (n) => (Math.floor((n / 1073741824) * 10) / 10).toString().replace(".", ",") + " GB";
  const spaceNote = document.getElementById("upload-space");

  // Checked again when a file is picked (the page may have been open for a while); the server re-checks on create.
  async function fetchSpace() {
    try {
      const res = await fetch("/api/upload-space", { headers: { Accept: "application/json" } });
      if (!res.ok) return null;
      const space = await res.json();
      // A clip without a match is small: the note about free space only matters when even that would not fit.
      const note = standalone && space.acceptable_bytes >= parseInt(form.dataset.maxBytes, 10) ? "" : space.note;
      if (spaceNote) { spaceNote.textContent = note; spaceNote.hidden = !note; }
      return space;
    } catch (e) { return null; }
  }

  function standaloneSizeProblem(file, space) {
    const max = parseInt(form.dataset.maxBytes, 10);
    if (file.size > max) return "Plik ma " + mb(file.size) + " MB — limit to " + form.dataset.maxLabel + ". Przytnij albo zmniejsz plik.";
    const resumes = space && space.active && space.active.filename === file.name && space.active.size === file.size;
    if (space && !resumes && file.size > space.acceptable_bytes) {
      return "Na serwerze zmieści się teraz plik do " + space.acceptable_label + ". Spróbuj później.";
    }
    return "";
  }

  // The browser reads the length from the file header; a format it cannot play just skips the check (the
  // server checks again after the upload).
  function durationProblem(file) {
    const maxSeconds = parseInt(form.dataset.maxSeconds, 10);
    return new Promise((resolve) => {
      const probe = document.createElement("video");
      const url = URL.createObjectURL(file);
      const done = (problem) => { URL.revokeObjectURL(url); probe.removeAttribute("src"); resolve(problem); };
      const timer = setTimeout(() => done(""), 5000);
      probe.preload = "metadata";
      probe.onloadedmetadata = () => {
        clearTimeout(timer);
        const total = Math.round(probe.duration);
        done(Number.isFinite(total) && total > maxSeconds + 0.5
          ? "Klip trwa " + Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0") + ", a najdłuższy dozwolony to " +
            Math.floor(maxSeconds / 60) + ":" + String(maxSeconds % 60).padStart(2, "0") + ". Przytnij plik przed wgraniem."
          : "");
      };
      probe.onerror = () => { clearTimeout(timer); done(""); };
      probe.src = url;
    });
  }

  function sizeProblem(file, space) {
    const max = space ? space.max_bytes : parseInt(form.dataset.maxBytes, 10);
    if (file.size > max) return "Plik ma " + gb(file.size) + " — limit to " + form.dataset.maxLabel + ". Podziel nagranie albo zmniejsz plik.";
    if (!space) return "";
    const resumes = space.active && space.active.filename === file.name && space.active.size === file.size;
    if (!resumes && file.size > space.acceptable_bytes) {
      return "Plik ma " + gb(file.size) + ", a na serwerze zmieści się teraz plik do " + space.acceptable_label
        + ". Spróbuj później albo zmniejsz plik.";
    }
    return "";
  }

  function togglePeriods(row) {
    row.querySelector(".content-periods").hidden = row.querySelector(".content-kind").value !== "multi";
  }

  async function pickStandalone() {
    const problemBox = document.getElementById("file-problem");
    problemBox.hidden = true;
    const file = input.files[0];
    rows = [];
    if (!file) return;
    const space = await fetchSpace();
    const problem = standaloneSizeProblem(file, space) || await durationProblem(file);
    if (problem) { problemBox.textContent = problem; problemBox.hidden = false; }
    rows = [{ file, blocked: !!problem }];
  }

  input.addEventListener("change", async () => {
    if (standalone) return pickStandalone();
    list.innerHTML = "";
    const space = input.files.length ? await fetchSpace() : null;
    rows = Array.from(input.files).map((file) => {
      const row = document.createElement("div");
      row.className = "file-row";
      const name = document.createElement("strong");
      name.textContent = file.name;  // text, not HTML
      row.append(name, " ", template.content.cloneNode(true));
      row.querySelector(".content-kind").addEventListener("change", () => togglePeriods(row));
      togglePeriods(row);
      if (canNotes) {
        row.appendChild(notesTemplate.content.cloneNode(true));
        row.querySelector(".notes-preview-btn").addEventListener("click", () => previewNotes(row));
      }
      const problem = sizeProblem(file, space);
      if (problem) {
        const warn = document.createElement("p");
        warn.className = "error-text small-note size-problem";
        warn.textContent = problem;
        row.appendChild(warn);
      }
      list.appendChild(row);
      return { file, row, blocked: !!problem };
    });
  });

  function notesOf(row) {
    const area = row.querySelector(".notes-text");
    return area ? area.value.replace(/\s+$/, "") : "";
  }

  function notesProblem(text) {
    if (text.length > MAX_CHARS) return "Notatki są za długie (maksymalnie " + MAX_CHARS + " znaków).";
    if (text && text.split("\n").length > MAX_LINES) return "Notatki mają za dużo linii (maksymalnie " + MAX_LINES + ").";
    return "";
  }

  async function previewNotes(row) {
    const box = row.querySelector(".notes-preview");
    const text = notesOf(row);
    box.textContent = "";
    const problem = notesProblem(text);
    if (problem) { box.textContent = problem; box.className = "notes-preview error-text"; return; }
    if (!text.trim()) { box.textContent = "Brak notatek."; box.className = "notes-preview muted"; return; }
    box.className = "notes-preview";
    try {
      const res = await fetch("/api/matches/" + matchId + "/notes/parse", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ text: text }),
      });
      if (!res.ok) {
        let detail = "";
        try { detail = (await res.json()).detail; } catch (e) { /* not JSON */ }
        throw new Error(typeof detail === "string" && detail ? detail : "Błąd serwera (" + res.status + ")");
      }
      renderPreview(box, await res.json());
    } catch (err) {
      box.textContent = "Nie udało się zrobić podglądu: " + err.message;
      box.className = "notes-preview error-text";
    }
  }

  function renderPreview(box, rows) {
    const good = rows.filter((r) => r.ok).length;
    const summary = document.createElement("p");
    summary.className = "small-note";
    summary.textContent = good + " z " + rows.length + " linii zamieni się w klipy; linie bez czasu zostaną pominięte. " +
      "Klipy powstaną jako nieopisane — opis zatwierdzisz później.";
    const table = document.createElement("table");
    table.className = "preview";
    const head = table.createTHead().insertRow();
    ["Linia", "Czas", "Sędzia", "Kategoria", "Opis", "Uwagi"].forEach((h) => {
      const th = document.createElement("th"); th.textContent = h; head.appendChild(th);
    });
    const body = table.createTBody();
    rows.forEach((r) => {
      const tr = body.insertRow();
      tr.className = !r.ok ? "bad" : (r.warnings.length ? "warn" : "");
      [r.line_no, r.ok ? r.clock : "—", r.official || "—", r.category || "—", r.description, r.warnings.join("; ")]
        .forEach((value, i) => {
          const td = tr.insertCell();
          td.textContent = String(value);  // text, not HTML
          if (i === 5) td.className = "warn-text";
        });
    });
    box.replaceChildren(summary, table);
  }

  async function sendNotes(url, text, pct) {
    if (!text.trim()) return;
    try {
      const res = await fetch(url + "/notes", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ text: text }),
      });
      if (!res.ok) {
        let detail = "";
        try { detail = (await res.json()).detail; } catch (e) { /* not JSON */ }
        throw new Error(typeof detail === "string" && detail ? detail : "błąd " + res.status);
      }
    } catch (err) {
      const warn = document.createElement("div");
      warn.className = "error-text small-note";
      warn.textContent = "Notatki nie zostały zapisane (" + err.message + "). Dodasz je po konwersji przyciskiem „Wklej notatki”.";
      pct.parentNode.appendChild(warn);
    }
  }

  function contentOf(row) {
    const kind = row.querySelector(".content-kind").value;
    if (kind !== "multi") return kind;
    const periods = Array.from(row.querySelectorAll(".content-periods input:checked")).map((c) => c.value);
    if (periods.length < 2) throw new Error("Dla kilku kwart zaznacz co najmniej dwie.");
    return periods.join(",");
  }

  function errorText(err) {
    const res = err.originalResponse;
    if (!res) return "Przerwano połączenie z serwerem. Wybierz plik i kliknij „Wgraj” ponownie — wgrywanie wznowi się od miejsca przerwania.";
    const status = res.getStatus();
    let detail = "";
    try { detail = JSON.parse(res.getBody()).detail; } catch (e) { /* not JSON */ }
    if (typeof detail !== "string") detail = "";
    if (status === 507) return "Brak miejsca na serwerze, spróbuj później.";
    if (status === 401) return "Sesja wygasła — zaloguj się ponownie i spróbuj jeszcze raz.";
    if (status === 403) return detail || "Brak uprawnień do wgrywania nagrań do tego meczu.";
    if (status === 413) return detail || "Plik jest za duży (limit " + form.dataset.maxLabel + ").";
    return detail || "Błąd serwera (" + status + ").";
  }

  // Retry dropped connections and server errors, but not out-of-space or limit refusals.
  function shouldRetry(err) {
    const res = err.originalResponse;
    if (!res) return navigator.onLine !== false;
    const status = res.getStatus();
    if (status === 507 || status === 501) return false;
    if (status === 409) return err.originalRequest && err.originalRequest.getMethod() !== "POST";
    return status >= 500 || status === 423;
  }

  function uploadOne(file, metadata, notes) {
    return new Promise((resolve, reject) => {
      const row = document.createElement("div");
      row.className = "upload-row";
      const fname = document.createElement("span"); fname.className = "fname"; fname.textContent = file.name;
      const bar = document.createElement("progress"); bar.max = 100; bar.value = 0;
      const pct = document.createElement("span"); pct.className = "pct"; pct.textContent = "0%";
      const stop = document.createElement("button"); stop.type = "button"; stop.className = "btn small danger"; stop.textContent = "Przerwij";
      row.append(fname, bar, pct, stop);
      box.appendChild(row);

      let notesDone = Promise.resolve();
      const upload = new tus.Upload(file, {
        endpoint: "/uploads/",
        chunkSize: CHUNK,
        retryDelays: [0, 1000, 3000, 5000, 10000, 20000, 30000],
        headers: { "X-CSRF-Token": csrf },
        metadata: Object.assign({ filename: file.name }, metadata),
        storeFingerprintForResuming: true,
        removeFingerprintOnSuccess: true,
        onShouldRetry: shouldRetry,
        onUploadUrlAvailable: () => { notesDone = sendNotes(upload.url, notes, pct); },
        onProgress: (sent, total) => {
          const p = Math.floor((sent / total) * 100);
          bar.value = p; pct.textContent = p + "% (" + mb(sent) + " / " + mb(total) + " MB)";
        },
        onSuccess: () => notesDone.then(() => {
          stop.remove();
          pct.textContent = standalone ? "wgrane" : "gotowe — konwersja w tle";
          resolve(upload.url);
        }),
        onError: (err) => {
          stop.remove();
          pct.textContent = errorText(err);
          pct.className = "pct error-text";
          const active = err.originalResponse && err.originalResponse.getHeader("X-Active-Upload");
          if (active) {
            const cancel = document.createElement("button");
            cancel.type = "button"; cancel.className = "btn small"; cancel.textContent = "Przerwij poprzednie wgrywanie";
            cancel.addEventListener("click", async () => {
              const r = await fetch(active, { method: "DELETE", headers: { "Tus-Resumable": "1.0.0", "X-CSRF-Token": csrf } });
              cancel.replaceWith(r.ok ? "Poprzednie wgrywanie przerwane — kliknij „Wgraj” ponownie." : "Nie udało się przerwać (" + r.status + ").");
            });
            row.appendChild(cancel);
          }
          reject(err);
        },
      });
      stop.addEventListener("click", () => {
        stop.disabled = true;
        upload.abort(true).then(() => { pct.textContent = "przerwano"; stop.remove(); reject(new Error("abort")); });
      });

      upload.findPreviousUploads().then((previous) => {
        const same = previous.find((p) => p.metadata && (standalone ? p.metadata.standalone === "1" : p.metadata.match_id === matchId));
        if (same) {
          upload.resumeFromPreviousUpload(same);
          pct.textContent = "wznawianie…";
          notesDone = sendNotes(upload.url, notes, pct);  // a resume does not create a session, so onUploadUrlAvailable is not called
        }
        upload.start();
      });
    });
  }

  window.addEventListener("beforeunload", (e) => {
    if (busy) { e.preventDefault(); e.returnValue = ""; }
  });

  function standaloneMetadata() {
    const field = (name) => (form.elements[name] ? form.elements[name].value : "");
    const checked = form.querySelector('input[name="function"]:checked');
    const crew = checked && checked.value === "crew";
    return {
      standalone: "1", league: field("league"), function: checked ? checked.value : "",
      referee_user: crew ? "" : field("referee_user"), referee_name: crew ? "" : field("referee_name"),
      category_id: field("category_id"), custom_category: field("custom_category"), description: field("description"),
      tags: Array.from(form.querySelectorAll('input[name="tag_ids"]:checked')).map((c) => c.value).join(","),
    };
  }

  async function trackConversion(url) {
    const panel = document.getElementById("convert-status");
    const bar = document.getElementById("convert-bar"), pct = document.getElementById("convert-pct");
    const text = document.getElementById("convert-text"), error = document.getElementById("convert-error");
    panel.hidden = false;
    for (;;) {
      let state = null;
      try {
        const res = await fetch(url + "/clip", { headers: { Accept: "application/json" } });
        if (res.ok) state = await res.json();
        else if (res.status === 404 || res.status === 410) { text.textContent = "Klip został usunięty."; return; }
      } catch (err) { /* a dropped connection: try again */ }
      if (state && state.state === "ready") { location.href = state.clip_url; return; }
      if (state && state.state === "error") {
        text.textContent = "Konwersja się nie powiodła.";
        error.textContent = state.message;
        error.hidden = false;
        return;
      }
      if (state && state.state === "converting") { bar.value = state.percent; pct.textContent = state.percent + "%"; text.textContent = "Konwersja klipu…"; }
      else { text.textContent = "Klip czeka w kolejce do konwersji…"; }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  }

  async function submitStandalone() {
    const ready = rows.filter((r) => !r.blocked);
    if (!ready.length) { alert(rows.length ? "Ten plik nie może zostać wgrany — sprawdź komunikat przy wyborze pliku." : "Wybierz plik wideo."); return; }
    const button = form.querySelector("button[type=submit]");
    button.disabled = true; busy = true;
    box.innerHTML = "";
    let url = null;
    try { url = await uploadOne(ready[0].file, standaloneMetadata(), ""); }
    catch (err) { /* the row shows the reason */ }
    busy = false;
    if (url) await trackConversion(url); else button.disabled = false;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (standalone) return submitStandalone();
    const ready = rows.filter((r) => !r.blocked);
    if (!ready.length) {
      if (rows.length) alert("Żaden z wybranych plików nie zmieści się teraz na serwerze.");
      return;
    }
    rows = ready;
    let contents;
    try { contents = rows.map((r) => contentOf(r.row)); }
    catch (err) { alert(err.message); return; }
    const notes = rows.map((r) => notesOf(r.row));
    const problem = notes.map(notesProblem).find(Boolean);
    if (problem) { alert(problem); return; }
    const label = document.getElementById("upload-label").value.trim();
    const button = form.querySelector("button[type=submit]");
    button.disabled = true; busy = true;
    box.innerHTML = "";
    let failed = false;
    for (let i = 0; i < rows.length; i++) {
      const { file } = rows[i];
      try {
        await uploadOne(file, {
          match_id: matchId, content: contents[i],
          label: rows.length > 1 && label ? label + " (" + file.name + ")" : label,
        }, notes[i]);
      }
      catch (err) { failed = true; if (err.message === "abort") break; }
    }
    busy = false; button.disabled = false;
    if (!failed) setTimeout(() => location.reload(), 800);
  });
})();
