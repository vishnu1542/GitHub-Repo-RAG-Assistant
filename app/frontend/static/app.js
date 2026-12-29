const state = {
  projectId: "",
  activeRepository: "",
  isReady: false,
};

const elements = {
  healthStatus: document.querySelector("#healthStatus"),
  repoForm: document.querySelector("#repoForm"),
  repoUrl: document.querySelector("#repoUrl"),
  analyzeButton: document.querySelector("#analyzeButton"),
  repoState: document.querySelector("#repoState"),
  statusTrack: document.querySelector("#statusTrack"),
  activeRepo: document.querySelector("#activeRepo"),
  projectId: document.querySelector("#projectId"),
  indexStatus: document.querySelector("#indexStatus"),
  chunkCount: document.querySelector("#chunkCount"),
  messages: document.querySelector("#messages"),
  chatForm: document.querySelector("#chatForm"),
  chatInput: document.querySelector("#chatInput"),
  sendButton: document.querySelector("#sendButton"),
};

function escapeHtml(value) {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function renderMarkdown(markdown) {
  const escaped = escapeHtml(markdown.trim());
  const withBlocks = escaped.replace(/```([\s\S]*?)```/g, (_, code) => {
    return `<pre><code>${code.trim()}</code></pre>`;
  });

  return withBlocks
    .split(/\n{2,}/)
    .map((block) => {
      if (block.startsWith("<pre>")) {
        return block;
      }

      return `<p>${block.replace(/\n/g, "<br>").replace(/`([^`]+)`/g, "<code>$1</code>")}</p>`;
    })
    .join("");
}

function setStatusRows(mode) {
  const rows = [...elements.statusTrack.querySelectorAll(".status-row")];
  rows.forEach((row) => row.classList.remove("active", "done"));

  if (mode === "running") {
    rows[0].classList.add("done");
    rows[1].classList.add("active");
    rows[2].classList.add("active");
  }

  if (mode === "done") {
    rows.forEach((row) => row.classList.add("done"));
  }
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });

  const data = await response.json().catch(() => ({}));

  if (!response.ok) {
    throw new Error(data.detail || "Something went wrong. Please try again.");
  }

  return data;
}

function appendMessage(role, content, sources = []) {
  const article = document.createElement("article");
  article.className = `message ${role}`;

  const sourceHtml = sources.length
    ? `<div class="sources">
        <h3>Sources</h3>
        <div class="source-list">
          ${sources
            .map((source) => {
              const name = source.file_path || source.file_name || "Source";
              const lines =
                source.start_line && source.end_line
                  ? ` Lines ${source.start_line}-${source.end_line}`
                  : "";
              return `<span class="source-chip">${escapeHtml(name)}${escapeHtml(lines)}</span>`;
            })
            .join("")}
        </div>
      </div>`
    : "";

  article.innerHTML = `
    <div class="message-bubble">
      ${role === "assistant" ? renderMarkdown(content) : `<p>${escapeHtml(content)}</p>`}
      ${sourceHtml}
    </div>
  `;

  elements.messages.appendChild(article);
  elements.messages.scrollTop = elements.messages.scrollHeight;

  return article;
}

function setChatEnabled(enabled) {
  state.isReady = enabled;
  elements.chatForm.classList.toggle("disabled", !enabled);
  elements.chatInput.disabled = !enabled;
  elements.sendButton.disabled = !enabled;
}

function setRepositoryLoading(isLoading) {
  elements.analyzeButton.disabled = isLoading;
  elements.repoUrl.disabled = isLoading;
  elements.analyzeButton.querySelector("span").textContent = isLoading
    ? "Analyzing"
    : "Analyze Repository";
}

async function checkHealth() {
  try {
    await requestJson("/api/health");
    elements.healthStatus.textContent = "Backend online";
    elements.healthStatus.classList.add("ready");
  } catch {
    elements.healthStatus.textContent = "Backend unavailable";
    elements.healthStatus.classList.add("error");
  }
}

elements.repoForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const repoUrl = elements.repoUrl.value.trim();
  if (!repoUrl) {
    return;
  }

  conversation.disabled = true;
  elements.messages.replaceChildren();
  elements.chatInput.value = "";
  elements.activeRepo.textContent = "No repository selected";
  elements.projectId.textContent = elements.chunkCount.textContent = "-";
  threads.replaceChildren();
  notes.replaceChildren();
  conversation.querySelectorAll("input").forEach(input => input.value = "");
  setRepositoryLoading(true);
  setChatEnabled(false);
  elements.statusTrack.hidden = false;
  setStatusRows("running");
  elements.repoState.textContent = "Analyzing repository";
  elements.repoState.className = "repo-state";

  try {
    const data = await requestJson("/api/repository", {
      method: "POST",
      body: JSON.stringify({ repo_url: repoUrl }),
    });

    state.projectId = data.project_id;
    state.activeRepository = `${data.owner}/${data.repository}`;

    elements.activeRepo.textContent = state.activeRepository;
    elements.projectId.textContent = data.project_id;
    elements.indexStatus.textContent = data.already_exists
      ? "Already indexed"
      : "Ready";
    elements.chunkCount.textContent = data.chunks || "-";
    elements.repoState.textContent = data.already_exists
      ? "Repository already indexed"
      : "Repository ready";
    elements.repoState.className = "repo-state ready";
    setStatusRows("done");
    await refresh();
    conversation.disabled = false;
    setChatEnabled(true);
    appendMessage("assistant", data.message);
    elements.chatInput.focus();
  } catch (error) {
    elements.repoState.textContent = "Repository error";
    elements.repoState.className = "repo-state error";
    elements.indexStatus.textContent = "Error";
    appendMessage("assistant", error.message);
  } finally {
    setRepositoryLoading(false);
  }
});

elements.chatForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = elements.chatInput.value.trim();
  if (!query || !state.isReady) {
    return;
  }

  appendMessage("user", query);
  elements.chatInput.value = "";
  elements.chatInput.style.height = "auto";
  busy(true);

  const loading = appendMessage("assistant", "Thinking through the retrieved code...");
  loading.classList.add("loading");

  try {
    const data = await requestJson("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        project_id: state.projectId,
        query,
        thread_id: threads.value || null,
        ...Object.fromEntries(["language", "file_path", "symbol_name"].map(key =>
          [key, document.getElementById(key).value.trim() || null])) ,
      }),
    });

    loading.remove();
    appendMessage("assistant", data.answer, data.sources || []);
    await refresh(data.thread_id, false);
  } catch (error) {
    loading.remove();
    appendMessage("assistant", error.message);
  } finally {
    busy(false);
    elements.chatInput.focus();
  }
});

elements.chatInput.addEventListener("input", () => {
  elements.chatInput.style.height = "auto";
  elements.chatInput.style.height = `${elements.chatInput.scrollHeight}px`;
});

elements.chatInput.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    elements.chatForm.requestSubmit();
  }
});

checkHealth();
const conversation = document.querySelector("#conversation");
const threads = document.querySelector("#threads");
const notes = document.querySelector("#notes");
const searchNotes = document.querySelector("#searchNotes");

function busy(value) {
  conversation.disabled = value;
  elements.analyzeButton.disabled = value;
  elements.repoUrl.disabled = value;
  setChatEnabled(!value);
}

function api(path, method = "GET", body) {
  return requestJson("/api/" + path + "?project_id=" + encodeURIComponent(state.projectId), {
    method, body: JSON.stringify(body),
  });
}

async function refresh(selected, render = true) {
  const list = await api("threads");
  const options = list.map(t => new Option(t.title, t.thread_id));
  threads.replaceChildren(...(options.length ? options : [new Option("New conversation", "")]));
  if (selected) threads.value = selected;
  if (render) {
    elements.chatInput.value = "";
    conversation.querySelectorAll("details:last-child input").forEach(input => input.value = "");
    elements.messages.replaceChildren();
    if (threads.value) {
      const history = await api("threads/" + threads.value);
      for (const turn of history.turns) {
        appendMessage("user", turn.question);
        appendMessage("assistant", turn.answer, turn.sources);
      }
    }
  }
  document.querySelector("#deleteThread").disabled = !threads.value;
  document.querySelector("#clearThread").disabled = !threads.value;
  await loadNotes();
}

async function manage(action) {
  busy(true);
  try {
    await action();
  } catch (error) {
    appendMessage("assistant", error.message);
  } finally {
    busy(false);
  }
}

async function loadNotes() {
  const list = await api("memories");
  notes.replaceChildren();
  for (const note of list) {
    const row = document.createElement("div");
    const label = document.createElement("p");
    label.textContent = note.content;
    row.append(label);
    for (const action of ["Edit", "Remove"]) {
      const button = document.createElement("button");
      button.textContent = action;
      button.onclick = () => manage(async () => {
        const path = "memories/" + note.id;
        if (action === "Edit") {
          const content = prompt("Update memory", note.content)?.trim();
          if (content) await api(path, "PATCH", {content});
        } else if (confirm("Remove this memory?")) {
          await api(path, "DELETE");
        }
        await loadNotes();
      });
      row.append(button);
    }
    notes.append(row);
  }
  searchNotes.oninput();
}
searchNotes.oninput = () => {
  for (const row of notes.children) {
    row.hidden = !row.firstChild.textContent.toLowerCase().includes(searchNotes.value.toLowerCase());
  }
};
threads.onchange = () => manage(() => refresh(threads.value));
document.querySelector("#newThread").onclick = () => manage(async () => {
  const created = await api("threads", "POST");
  await refresh(created.thread_id);
});
for (const action of ["clear", "delete"]) {
  document.querySelector("#" + action + "Thread").onclick = () => manage(async () => {
    if (!threads.value || !confirm("Remove this conversation’s messages and memories?")) return;
    const clear = action === "clear";
    await api("threads/" + threads.value + (clear ? "/memory" : ""), "DELETE");
    await refresh(clear ? threads.value : undefined);
  });
}
