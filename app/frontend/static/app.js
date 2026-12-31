"use strict";

const $ = id => document.getElementById(id);
const state = { projectId: "", repo: "", thread: "", busy: false, ready: false };
const filters = ["language", "file_path", "symbol_name"];
const icon = name => '<svg class="icon" aria-hidden="true"><use href="#i-' + name + '"/></svg>';
const md = window.markdownit({ html: false, linkify: false, breaks: false });
const escapeHtml = md.utils.escapeHtml;

// Allow Markdown formatting without embedding remote images or executable markup.
md.renderer.rules.image = (tokens, i) => escapeHtml(tokens[i].content);
md.validateLink = url => /^https?:\/\//i.test(url);
md.renderer.rules.link_open = (tokens, i, options, env, renderer) => {
  tokens[i].attrSet("target", "_blank");
  tokens[i].attrSet("rel", "noopener noreferrer");
  return renderer.renderToken(tokens, i, options);
};
md.renderer.rules.table_open = () => '<div class="table-wrap" tabindex="0" role="region" aria-label="Answer table"><table>';
md.renderer.rules.table_close = () => "</table></div>";
md.renderer.rules.fence = (tokens, i) => {
  const { content, info } = tokens[i];
  const language = info.trim().split(/\s+/)[0].toLowerCase();
  const known = /^[\w+#.-]{1,30}$/.test(language) && window.hljs?.getLanguage(language);
  const code = known ? window.hljs.highlight(content, {language, ignoreIllegals:true}).value : escapeHtml(content);
  return '<div class="snippet"><div class="code-head"><span>' +
    escapeHtml(language || "code") + '</span><button class="copy-code">' + icon("copy") +
    'Copy code</button></div><pre tabindex="0"><code>' + code + '</code></pre></div>';
};

function sourceLink(source) {
  const {file_path: path, commit_sha: sha, start_line: start, end_line: end} = source;
  const valid = path && /^[a-f0-9]{40,64}$/i.test(sha) && !path.split("/").includes("..");
  const label = document.createElement(valid ? "a" : "span");
  label.className = "source-chip";
  if (valid) {
    label.href = "https://github.com/" + state.repo + "/blob/" + sha + "/" +
      path.split("/").map(encodeURIComponent).join("/") + (start ? "#L" + start + (end > start ? "-L" + end : "") : "");
    label.target = "_blank";
    label.rel = "noopener noreferrer";
  }
  label.textContent = (path || source.file_name || "Source") + (start ? ":" + start + (end > start ? "–" + end : "") : "");
  return label;
}

function showSources(body, sources) {
  const references = new Map();
  const footer = document.createElement("footer");
  footer.className = "sources";
  footer.innerHTML = '<span class="caption">Sources</span>';
  for (const source of sources) {
    const link = sourceLink(source);
    const key = "[" + source.file_path + ":" + source.start_line + "-" + source.end_line + "]";
    references.set(key, link);
    footer.append(link);
  }
  // Only link references matching metadata supplied by the backend.
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) {
    const node = walker.currentNode;
    if (!node.parentElement.closest("a,code,pre,button") && node.data.includes("[")) nodes.push(node);
  }
  for (const node of nodes) {
    const fragment = document.createDocumentFragment();
    let text = node.data;
    while (text) {
      const hit = [...references.keys()].filter(key => text.includes(key))
        .sort((a,b) => text.indexOf(a) - text.indexOf(b))[0];
      if (!hit) break;
      const i = text.indexOf(hit);
      fragment.append(text.slice(0,i), references.get(hit).cloneNode(true));
      text = text.slice(i + hit.length);
    }
    fragment.append(text);
    node.replaceWith(fragment);
  }
  body.append(footer);
}

function appendMessage(role, content, sources = []) {
  const article = document.createElement("article");
  article.className = "message " + role;
  if (role === "user") {
    article.textContent = content;
  } else {
    article.innerHTML = '<header><img width="23" height="23" src="/static/mark.svg" alt="">RepoLens</header><div class="answer"></div>';
    const body = article.querySelector(".answer");
    if (role === "loading") {
      body.textContent = content;
    } else {
      body.innerHTML = md.render(content);
      if (sources.length) showSources(body, sources);
      const copy = document.createElement("button");
      copy.className = "text-button";
      copy.innerHTML = icon("copy") + "Copy answer";
      copy.onclick = () => copyText(copy, content);
      article.append(copy);
    }
  }
  $("messages").append(article);
  return article;
}

async function copyText(button, text) {
  const original = button.innerHTML;
  button.disabled = true;
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "Copied";
  } catch {
    button.textContent = "Copy unavailable";
  }
  setTimeout(() => { button.innerHTML = original; button.disabled = false; }, 1700);
}

$("messages").addEventListener("click", event => {
  const button = event.target.closest(".copy-code");
  if (button) copyText(button, button.closest(".snippet").querySelector("code").textContent);
});

async function requestJson(url, method = "GET", body) {
  const response = await fetch(url, {
    method, headers: {"Content-Type":"application/json"}, body:JSON.stringify(body)
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    const detail = data?.detail;
    throw new Error(typeof detail === "string" ? detail : detail?.[0]?.msg || "Request failed. Please try again.");
  }
  return data;
}

function api(path, method, body) {
  return requestJson("/api/" + path + "?project_id=" + encodeURIComponent(state.projectId), method, body);
}

function notice(message = "", retry) {
  $("notice").hidden = !message;
  $("notice").querySelector("span").textContent = message;
  $("retry").hidden = !retry;
  $("retry").onclick = retry || null;
}

function setBusy(value) {
  state.busy = value;
  for (const id of ["switchRepo","retry","repoUrl","analyzeButton"]) $(id).disabled = value;
  document.querySelectorAll("[data-repo]").forEach(button => button.disabled = value);
  const disabled = value || !state.ready;
  for (const id of ["chatInput","sendButton","conversation","quickNew"]) $(id).disabled = disabled;
  $("clearThread").disabled = $("deleteThread").disabled = !state.thread;
}

async function manage(action) {
  if (state.busy) return;
  setBusy(true);
  notice();
  try {
    await action();
  } catch (error) {
    notice(error.message);
  } finally {
    setBusy(false);
  }
}

function startScreen() {
  const welcome = document.createElement("section");
  welcome.className = "welcome";
  welcome.innerHTML = '<img src="/static/mark.svg" width="44" height="44" alt=""><h1>What would you like to know?</h1><p></p>';
  welcome.querySelector("p").textContent = "Ask about " + state.repo + " or start with a suggestion.";
  for (const question of ["How is this project organized?", "How do I run it locally?", "Where does execution start?"]) {
    const button = document.createElement("button");
    button.innerHTML = icon("chat") + question + icon("arrow");
    button.onclick = () => {
      $("chatInput").value = question;
      resizeInput();
      $("chatInput").focus();
    };
    welcome.append(button);
  }
  $("messages").replaceChildren(welcome);
}

function clearFilters() {
  filters.forEach(id => $(id).value = "");
  $("filterCount").textContent = "";
}
$("resetFilters").onclick = clearFilters;
filters.forEach(id => $(id).oninput = () => {
  $("filterCount").textContent = filters.filter(key => $(key).value.trim()).length || "";
});

async function refresh(selected, render = true) {
  // Load before replacing the transcript so a failed switch keeps the current chat intact.
  try {
    const list = await api("threads");
    const current = list.find(t => t.thread_id === selected) || list[0];
    const tid = current?.thread_id || "";
    const history = render && tid ? await api("threads/" + tid) : null;
    const options = list.map(t => new Option(t.title, t.thread_id));
    $("threads").replaceChildren(...(options.length ? options : [new Option("New conversation", "")]));
    $("threads").value = state.thread = tid;
    $("chatTitle").textContent = current?.title || "New conversation";
    if (render) {
      $("chatInput").value = "";
      resizeInput();
      clearFilters();
      $("messages").replaceChildren();
      for (const turn of history?.turns || []) {
        appendMessage("user", turn.question);
        appendMessage("assistant", turn.answer, turn.sources);
      }
      if (!$("messages").childElementCount) startScreen();
      $("messages").scrollTop = $("messages").scrollHeight;
    }
    state.ready = true;
  } catch (error) {
    $("threads").value = state.thread;
    state.ready = false;
    notice("Could not load conversations. " + error.message, () => manage(() => refresh(selected)));
    return;
  }
  try {
    await loadNotes();
  } catch (error) {
    $("notes").replaceChildren();
    notice("Could not load memories. " + error.message, () => manage(loadNotes));
  }
}

$("repoForm").onsubmit = event => {
  event.preventDefault();
  const url = $("repoUrl").value.trim();
  if (!url) return;
  manage(async () => {
    $("repoState").hidden = false;
    $("repoState").textContent = "Checking GitHub and indexing files. Larger repositories may take a few minutes.";
    $("repoState").className = "working";
    $("analyzeButton").querySelector("span").textContent = "Analyzing…";
    let data;
    try {
      data = await requestJson("/api/repository", "POST", {repo_url:url});
    } catch (error) {
      $("repoState").textContent = error.message;
      $("repoState").className = "error";
      return;
    } finally {
      $("analyzeButton").querySelector("span").textContent = "Analyze repository";
    }
    state.projectId = data.project_id;
    state.repo = data.owner + "/" + data.repository;
    state.thread = "";
    $("activeRepo").textContent = state.repo;
    $("indexStatus").textContent = "Indexed";
    $("chunkCount").textContent = data.chunks.toLocaleString();
    $("home").hidden = true;
    $("workspace").hidden = false;
    document.body.classList.add("connected");
    $("chatTitle").textContent = "Loading conversations…";
    $("messages").replaceChildren();
    $("notes").replaceChildren();
    $("searchNotes").value = "";
    $("threads").replaceChildren();
    await refresh();
    if (!state.ready) $("chatTitle").textContent = "Conversation unavailable";
  });
};

document.querySelectorAll("[data-repo]").forEach(button => button.onclick = () => {
  $("repoUrl").value = "https://github.com/" + button.dataset.repo;
  $("repoUrl").focus();
  $("repoState").hidden = true;
});

$("switchRepo").onclick = () => {
  sidebar(false);
  state.ready = false;
  $("workspace").hidden = true;
  $("home").hidden = false;
  document.body.classList.remove("connected");
  $("repoState").hidden = true;
  $("repoUrl").select();
};

$("chatForm").onsubmit = event => {
  event.preventDefault();
  const query = $("chatInput").value.trim();
  if (!query || !state.ready || state.busy) return;
  manage(async () => {
    $("messages").querySelector(".welcome")?.remove();
    const question = appendMessage("user",query);
    $("chatInput").value = "";
    resizeInput();
    const loading = appendMessage("loading","Searching the repository…");
    $("messages").scrollTop = $("messages").scrollHeight;
    try {
      const data = await requestJson("/api/chat", "POST", {
        project_id:state.projectId, thread_id:state.thread || null, query,
        ...Object.fromEntries(filters.map(key => [key,$(key).value.trim() || null]))
      });
      loading.remove();
      const answer = appendMessage("assistant",data.answer,data.sources);
      answer.scrollIntoView({block:"start"});
      await refresh(data.thread_id,false);
    } catch (error) {
      question.remove();
      loading.remove();
      if (!$("messages").childElementCount) startScreen();
      $("chatInput").value = query;
      resizeInput();
      throw error;
    }
  }).then(() => $("chatInput").focus());
};

function resizeInput() {
  const input = $("chatInput");
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight,160) + "px";
}
$("chatInput").oninput = resizeInput;
$("chatInput").onkeydown = event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("chatForm").requestSubmit();
  }
};

function sidebar(open) {
  $("workspace").classList.toggle("expanded",open);
  $("menu").setAttribute("aria-expanded",String(open));
  $("shade").hidden = !open;
  $("sidebar").inert = small.matches && !open;
  document.querySelector(".chat-panel").inert = small.matches && open;
  if (open) $("closeSidebar").focus();
}
const small = matchMedia("(max-width: 760px)");
small.onchange = () => sidebar(false);
sidebar(false);
$("menu").onclick = () => sidebar($("shade").hidden);
$("closeSidebar").onclick = $("shade").onclick = () => { sidebar(false); $("menu").focus(); };
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && !$("shade").hidden) $("closeSidebar").click();
});

$("threads").onchange = () => {
  sidebar(false);
  manage(() => refresh($("threads").value));
};
$("quickNew").onclick = $("newThread").onclick = () => manage(async () => {
  const created = await api("threads","POST");
  sidebar(false);
  await refresh(created.thread_id);
});
for (const action of ["clear","delete"]) {
  $(action + "Thread").onclick = () => manage(async () => {
    if (!state.thread || !confirm("Remove this conversation’s messages and memories?")) return;
    const clear = action === "clear";
    await api("threads/" + state.thread + (clear ? "/memory" : ""),"DELETE");
    sidebar(false);
    await refresh(clear ? state.thread : undefined);
  });
}

async function loadNotes() {
  const list = await api("memories");
  $("notes").replaceChildren();
  for (const note of list) {
    const row = document.createElement("div");
    const label = document.createElement("p");
    label.textContent = note.content;
    row.append(label);
    for (const action of ["Edit","Remove"]) {
      const button = document.createElement("button");
      button.textContent = action;
      button.onclick = () => manage(async () => {
        const path = "memories/" + note.id;
        if (action === "Edit") {
          const content = prompt("Update memory", note.content)?.trim();
          if (content) await api(path,"PATCH",{content});
        } else if (confirm("Remove this memory?")) await api(path,"DELETE");
        await loadNotes();
      });
      row.append(button);
    }
    $("notes").append(row);
  }
  $("searchNotes").oninput();
}
$("searchNotes").oninput = () => {
  for (const row of $("notes").children) {
    row.hidden = !row.firstChild.textContent.toLowerCase().includes($("searchNotes").value.toLowerCase());
  }
};
$("theme").onclick = () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("repo-theme",next); } catch {}
};
requestJson("/api/health").then(() => {
  $("healthStatus").textContent = "System online";
  $("healthStatus").classList.add("online");
}).catch(() => $("healthStatus").textContent = "Backend unavailable");
