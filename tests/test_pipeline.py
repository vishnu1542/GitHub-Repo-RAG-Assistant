from base64 import b64encode
from types import SimpleNamespace as NS
from typing import ClassVar

import numpy as np
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from app import main
from app.chunker.chunker import parse_and_chunk_files
from app.embeddings import embedding
from app.llm import assistance
from app.memory import Memory
from app.parser.language import detect
from app.vector_store.vector_store import COLLECTION, VectorStore, filters

FILES = {
    "a.py": "# café\nimport os\nclass Auth:\n    def validate(self): return True",
    "A.java": "class App { App() {} void run() {} }",
    "index.js": "export function login() { return 1; }",
    "t.ts": "export interface User { name: string; }",
    "f.cpp": "class Foo { public: void bar() {} };",
    "f.c": "int main(void) {return 0;}",
    "f.cs": "class Foo { void Bar() {} }",
    "g.go": "package main\ntype Data struct { X int }\nfunc run() {}",
    "r.rs": "struct X {}\nimpl X { fn run() {} }",
    "a.php": "<?php class Foo { function run() {} }",
    "a.rb": "class Foo\n def run\n end\nend",
    "a.kt": "fun run() = 1",
    "a.swift": "func run() {}",
    "a.html": "<section>Test</section>",
    "a.css": "body { color: red; }",
    "q.sql": "CREATE TABLE users (id INT);",
    "start": "#!/usr/bin/env bash\necho hello",
    "f.json": '[{"key":1}]',
    "f.yaml": "test: true",
    "a.md": "# Heading\nText",
}


def chunks(path, code):
    return parse_and_chunk_files(
        [
            {
                "path": path,
                "file_name": path,
                "code": code,
                "language": detect(path, code),
            }
        ]
    )


@pytest.mark.parametrize("path", FILES)
def test_languages(path):
    docs = chunks(path, FILES[path])
    assert docs
    for doc in docs:
        m = doc.metadata
        assert m["strategy"] == "ast"
        assert m["language"]
        assert doc.page_content == "\n".join(
            FILES[path].split("\n")[m["start_line"] - 1 : m["end_line"]]
        )


def test_fallback_and_large(caplog):
    assert chunks("bad.py", "def broken(:")[0].metadata["strategy"] == "structural"
    assert "syntax errors" in caplog.text
    code = (
        "@app.get('/')\ndef hello():\n" + "    print('ok')\n" * 300 + "    return True"
    )
    docs = chunks("a.py", code)
    assert len(docs) > 1 and docs[0].page_content.startswith("@app")
    assert docs[-1].metadata["end_line"] == 303
    assert all("hello" in d.metadata["symbols"] for d in docs)
    assert len(chunks("a.json", '"' + "a" * 5000 + '"')) > 1


class Repo:
    owner = NS(login="test")
    name = "app"
    html_url = "https://github.com/test/app"
    id = 1
    private = False
    visibility = "public"
    default_branch = "main"
    sha = "first"
    files: ClassVar[dict] = {
        **FILES,
        ".gitignore": "skip.py",
        "skip.py": "ignored",
        "build/d.py": "a",
        "a.min.js": "js",
        "bin.py": "\0",
        "file.xyz": "x",
        "junk.js": "// @generated",
    }

    def get_branch(self, branch):
        return NS(commit=NS(sha=self.sha))

    def get_git_tree(self, sha, recursive):
        assert sha == self.sha
        return NS(
            truncated=False,
            tree=[
                NS(path=k, type="blob", size=len(v.encode()), mode="100644", sha=k)
                for k, v in self.files.items()
            ],
        )

    def get_git_blob(self, key):
        return NS(content=b64encode(self.files[key].encode()))


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MEMORY_DB", str(tmp_path / "test.sqlite"))
    monkeypatch.setenv("RECENT_TURNS", "2")
    monkeypatch.setenv("EMBED_BATCH_SIZE", "3")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake")
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("SUPPORTED_LANGUAGES", raising=False)
    index = VectorStore(QdrantClient(":memory:"))
    repo = Repo()
    calls = []

    def embed(self, text):
        calls.append(text)
        vec = np.ones(384, dtype="float32")
        return [vec for t in text] if isinstance(text, list) else vec

    prompts = []

    import json

    import httpx
    from openai import OpenAI

    reply = {"text": "See Auth [1] [99]", "status": 200}
    models = []
    monkeypatch.setattr(assistance, "_gemma_retry_at", 0.0)

    def respond(request):
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer fake"
        payload = json.loads(request.content)
        models.append(payload["model"])
        assert payload["model"] in ("google/gemma-4-31b-it:free", "openrouter/free")
        if reply.get("busy") and payload["model"] == assistance.GEMMA:
            return httpx.Response(
                429,
                json={
                    "error": {
                        "message": "Provider returned error",
                        "metadata": {
                            "raw": "Gemma is temporarily rate-limited upstream"
                        },
                    }
                },
            )
        prompts.append(payload["messages"])
        if "error" in reply:
            return httpx.Response(
                reply["status"], json={"error": {"message": reply["error"]}}
            )
        return httpx.Response(
            reply["status"],
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply["text"]},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    def client_factory(**kw):
        assert kw["max_retries"] == 0
        return OpenAI(
            **kw, http_client=httpx.Client(transport=httpx.MockTransport(respond))
        )

    monkeypatch.setattr(main, "store", lambda: index)
    monkeypatch.setattr(
        "app.github_repo_loader.repo_loader.Github",
        lambda **kw: NS(get_repo=lambda name: repo),
    )
    monkeypatch.setattr(embedding.LocalEmbedder, "_vectors", embed)
    monkeypatch.setattr(assistance, "OpenAI", client_factory)
    client = TestClient(main.app)

    def analyze():
        return client.post("/api/repository", json={"repo_url": repo.html_url})

    return NS(**locals())


def test_api(env):
    c = env.client
    assert c.get("/api/health").json()["status"] == "ok"
    home = c.get("/")
    assert home.headers["cache-control"] == "no-cache"
    assert 'id="threads"' in home.text
    version = main.templates.env.globals["asset_version"]
    for asset in (
        "styles.css",
        "vendor/markdown-it.min.js",
        "vendor/highlight.min.js",
        "app.js",
    ):
        assert f'/static/{asset}?v={version}"' in home.text
    assert "/api/chat" in c.get("/static/app.js").text
    data = env.analyze().json()
    assert data["indexed_files"] == 20
    assert env.analyze().json()["already_exists"]
    assert all(len(group) <= 3 for group in env.calls)
    req = {
        "project_id": data["project_id"],
        "query": "Explain authentication",
        "symbol_name": "validate",
        "file_path": "a.py",
        "language": "python",
    }
    result = c.post("/api/chat", json=req).json()
    assert result["sources"][0]["file_path"] == "a.py"
    assert "[a.py:3-4]" in result["answer"] and "99" not in result["answer"]
    req.update(thread_id=result["thread_id"], query="Where is it?")
    assert c.post("/api/chat", json=req).status_code == 200
    assert (
        "authentication" in env.calls[-1][0]
        and "authentication" in env.prompts[-1][1]["content"]
    )
    assert TestClient(main.app).post("/api/chat", json=req).status_code == 404
    req["language"] = "java"
    assert not c.post("/api/chat", json=req).json()["sources"]
    assert (
        c.post(
            "/api/chat", json={"project_id": "test_app", "query": "entry point"}
        ).status_code
        == 200
    )
    path = "/api/threads/" + result["thread_id"]
    p = {"project_id": "test_app"}
    assert c.get(path, params=p).json()["summary"]
    assert c.get(path, params={"project_id": "other"}).status_code == 404
    assert len(c.get("/api/threads", params=p).json()) == 2
    notes = c.get("/api/memories", params=p).json()
    url = "/api/memories/" + notes[0]["id"]
    assert c.patch(url, params=p, json={"content": "updated"}).status_code == 200
    assert c.delete(url, params=p).status_code == 200
    assert c.delete(path + "/memory", params=p).status_code == 200
    assert not c.get(path, params=p).json()["turns"]
    assert c.delete(path, params=p).status_code == 200
    assert c.get(path, params=p).status_code == 404


def test_rollback(env, monkeypatch):
    assert env.analyze().status_code == 200
    first = env.index.current("test_app")
    env.repo.sha = "second"
    original = embedding.LocalEmbedder.embed_documents

    def broken(self, docs):
        if len(env.calls) > baseline:
            raise RuntimeError("provider down")
        return original(self, docs)

    baseline = len(env.calls)
    with monkeypatch.context() as m:
        m.setattr(embedding.LocalEmbedder, "embed_documents", broken)
        assert env.analyze().status_code == 502
    assert env.index.current("test_app") == first
    assert env.index.client.count(COLLECTION).count == first["chunks"] + 1
    assert env.analyze().status_code == 200
    assert env.index.current("test_app")["commit_sha"] == "second"
    assert not env.index.client.count(
        COLLECTION, count_filter=filters(generation=first["active"])
    ).count


def test_reopen(env):
    m = Memory("a", "repo")
    t = m.create()
    m.save(t, "we decided to use SQLite", "ok", [], "old")
    m.save(t, "hi", "hello", [], "old")
    fresh = Memory("a", "repo")
    assert len(fresh.history(t)["turns"]) == 2
    assert len(fresh.notes()) == 1 and fresh.notes("SQLite", "old")
    assert not fresh.notes("unrelated", "old") and not fresh.notes("SQLite", "new")
    assert not Memory("a", "other").notes() and not Memory("b", "repo").notes()
    assert not fresh.context(fresh.create(), "it", "old")[1]
    fresh.clear(t, True)
    assert not fresh.notes()


def test_dimensions():
    client = QdrantClient(":memory:")
    client.create_collection(
        COLLECTION,
        vectors_config=models.VectorParams(size=32, distance=models.Distance.COSINE),
    )
    with pytest.raises(RuntimeError):
        VectorStore(client)


def test_repository_filter(env):
    assert env.analyze().status_code == 200
    env.repo.name = "other"
    env.repo.id = 2
    env.repo.files = {"separate.py": "def separate(): pass"}
    assert env.analyze().status_code == 200
    for project, path in [("test_app", "separate.py"), ("test_other", "a.py")]:
        result = env.client.post(
            "/api/chat",
            json={"project_id": project, "query": "test", "file_path": path},
        )
        assert result.json()["sources"] == []


def test_restart(env):
    import subprocess
    import sys

    m = Memory("visitor", "project")
    tid = m.create()
    m.save(tid, "I prefer diagrams", "ok", [], "old")
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"from app.memory import Memory; m=Memory('visitor','project');assert m.history('{tid}')['turns'][0]['answer']=='ok' and m.notes()",
        ],
        check=True,
    )


def test_browser(env):
    env.repo.sha = "a" * 40
    env.reply["text"] = """## Authentication

Check the **token** in `items[1]` first. [1]

| Step | Input | Output | Status | Explanation | Fallback |
| --- | --- | --- | --- | --- | --- |
| Verify | Token | User | OK | Valid | Reject |

```python
print(items[1])
```

<img src=x onerror="alert(1)">
[unsafe](javascript:alert(1))"""
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        def handle(route):
            req = route.request
            result = env.client.request(
                req.method,
                req.url.replace("http://testserver", ""),
                content=req.post_data,
                headers={"content-type": "application/json"},
            )
            route.fulfill(
                status=result.status_code,
                content_type=result.headers["content-type"],
                body=result.content,
            )

        page.route("http://testserver/**", handle)
        page.goto("http://testserver/")
        sync.expect(page.locator("#healthStatus")).to_have_text("System online")
        sync.expect(page.locator(".topbar")).to_have_css("height", "72px")
        sync.expect(page.locator("#analyzeButton")).to_be_in_viewport()
        assert page.locator(".url-box").evaluate(
            "el => Math.abs(el.getBoundingClientRect().x * 2 + el.offsetWidth - innerWidth) < 2"
        )
        page.fill("#repoUrl", env.repo.html_url)
        page.click("#analyzeButton")
        page.fill("#chatInput", "Explain authentication")
        page.click("#sendButton")
        page.wait_for_selector(".source-chip")
        sync.expect(page.locator(".answer h2")).to_have_text("Authentication")
        sync.expect(page.locator(".answer strong")).to_have_text("token")
        sync.expect(page.locator(".answer p code")).to_have_text("items[1]")
        sync.expect(page.locator(".answer pre code")).to_have_text("print(items[1])")
        sync.expect(page.locator(".copy-code")).to_be_visible()
        sync.expect(
            page.locator(".answer img, .answer a[href^='javascript:']")
        ).to_have_count(0)
        sync.expect(page.locator(".sources a")).to_have_count(1)
        page.set_viewport_size({"width": 390, "height": 844})
        page.click("#theme")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".table-wrap").evaluate(
            "el => el.scrollWidth > el.clientWidth"
        )
        page.click("#menu")
        page.click("#newThread")
        page.set_viewport_size({"width": 1280, "height": 800})
        sync.expect(page.locator("#threads option")).to_have_count(2)
        page.select_option("#threads", index=1)
        page.wait_for_selector(".source-chip")
        sync.expect(page.locator(".answer th")).to_have_count(6)
        sync.expect(page.locator(".answer strong")).to_have_text("token")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("#clearThread")
        sync.expect(page.locator(".source-chip")).to_have_count(0)
        assert not errors
        browser.close()


def test_invalid_repo(env):
    assert (
        env.client.post(
            "/api/repository", json={"repo_url": "https://example.com/a/b"}
        ).status_code
        == 400
    )
    env.repo.private = True
    assert env.analyze().status_code == 400
    assert env.client.post("/api/chat", json={"query": "where?"}).status_code == 422


def test_symbols_and_filters(monkeypatch):
    monkeypatch.delenv("SUPPORTED_LANGUAGES", raising=False)
    for path, symbol in [
        ("A.java", "run"),
        ("g.go", "Data"),
        ("f.cpp", "bar"),
        ("q.sql", "users"),
        ("t.ts", "User"),
        ("r.rs", "run"),
        ("a.php", "run"),
    ]:
        assert any(symbol in d.metadata["symbols"] for d in chunks(path, FILES[path]))
    assert detect("a.tsx", "") == "typescript"
    assert detect("a.h", "namespace X {}") == "cpp"
    monkeypatch.setenv("SUPPORTED_LANGUAGES", "java")
    assert not detect("a.py", "")


def test_no_fabricated_citation(env):
    assert env.analyze().status_code == 200
    env.reply["text"] = "Fake [123]"
    response = env.client.post(
        "/api/chat", json={"project_id": "test_app", "query": "where?"}
    ).json()
    assert not response["sources"] and "Fake" not in response["answer"]


def test_local_qdrant_restart(tmp_path, monkeypatch):
    from app.vector_store.vector_store import store

    for name in ("QDRANT_URL", "Qdrant_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QDRANT_PATH", str(tmp_path / "qdrant"))
    index = store()
    docs = chunks("module.py", "def load(): pass")
    index.publish(
        "test_app",
        {"commit_sha": "one"},
        docs,
        NS(embed_documents=lambda _: [[1.0] * 384]),
    )
    index.client.close()
    store.cache_clear()
    try:
        assert store().current("test_app")["commit_sha"] == "one"
    finally:
        store().client.close()
        store.cache_clear()


def test_missing_credentials(env, monkeypatch):
    monkeypatch.delenv("HF_INFERENCE", raising=False)
    monkeypatch.setenv("HF_TOKEN", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    assert env.analyze().status_code == 200
    response = env.client.post(
        "/api/chat", json={"project_id": "test_app", "query": "Where?"}
    )
    assert response.status_code == 503
    assert "OPENROUTER_API_KEY" in response.json()["detail"]


def test_local_embeddings_offline(monkeypatch):
    from pathlib import Path

    from app.retrieval.retriever import Retriever

    directory = Path("data/bge-small-en-v1.5")
    if not (directory / "onnx/model.onnx").is_file():
        pytest.skip("Run after downloading the local BGE model")
    monkeypatch.setenv("EMBED_MODEL_DIR", str(directory))
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    embedder = embedding.LocalEmbedder()
    docs = chunks("weather.py", "def forecast(): return 'sunny'") + chunks(
        "auth.py", "def validate_token(jwt): return verify_signature(jwt)"
    )
    vector = embedder.embed_query("Where is the JWT token validated?")
    assert len(vector) == 384 and np.isclose(np.linalg.norm(vector), 1)
    index = VectorStore(QdrantClient(":memory:"))
    index.publish("demo", {"commit_sha": "one"}, docs, embedder)
    results = Retriever(index.client, embedder).retrieve(
        "Where is the JWT token validated?", "demo", index.current("demo")["active"]
    )
    assert results[0].metadata["file_path"] == "auth.py"


@pytest.mark.parametrize(
    "provider_status, expected",
    [(401, 503), (403, 503), (429, 429), (404, 503), (503, 503)],
)
def test_gemma_errors(env, provider_status, expected):
    assert env.analyze().status_code == 200
    env.reply["status"] = provider_status
    response = env.client.post(
        "/api/chat", json={"project_id": "test_app", "query": "where?"}
    )
    assert response.status_code == expected
    assert env.models == [assistance.GEMMA]
    assert "OpenRouter" in response.json()["detail"]


def test_management_key_error(env):
    assert env.analyze().status_code == 200
    env.reply.update(
        status=403, error="Management key does not have permission for this request"
    )
    response = env.client.post(
        "/api/chat", json={"project_id": "test_app", "query": "where?"}
    )
    assert response.status_code == 403
    assert "standard API key" in response.json()["detail"]
    assert "openrouter.ai/settings/keys" in response.json()["detail"]


def test_free_fallback_and_cooldown(env):
    assert env.analyze().status_code == 200
    env.reply["busy"] = True
    for _ in range(2):
        response = env.client.post(
            "/api/chat", json={"project_id": "test_app", "query": "Where?"}
        )
        assert response.status_code == 200 and response.json()["sources"]
    assert env.models == [assistance.GEMMA, "openrouter/free", "openrouter/free"]


def test_reject_paid_model(env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODEL", "google/gemma-4-31b-it")
    with pytest.raises(ValueError, match="free model"):
        assistance.CodeAssistant()
    assert not env.models
