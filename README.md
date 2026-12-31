# RepoLens · GitHub Code Assistance

Ask questions about a public GitHub repository and follow the citations back to the code. RepoLens indexes 20 programming languages, configuration files and documentation. FastAPI serves the interface and API together.

![RepoLens chat showing a comparison table, highlighted Python code and file citations](docs/chat.png)

*Illustrative conversation using a fictional storefront repository.*

## Explore a repository

1. Paste a repository URL such as `https://github.com/pallets/flask` or choose an example. Select **Analyze repository**.
2. Try “Where does a request first enter the application?” Press **Enter** to send or **Shift+Enter** for a new line. Use **Code filters** to narrow a question by language, file or symbol.
3. Open a source citation to inspect the relevant lines on GitHub at the indexed commit. **Copy code** copies a single example. **Copy answer** copies the full Markdown reply.
4. Choose **New chat** to start a separate discussion. To resume later, open the same repository in the same browser and select a saved chat under **Conversations**. If history fails to load, use **Retry**. **Repository memories** lets you search, edit and remove saved notes.

On phones, open the top-left menu for repository controls. The theme button switches between light and dark mode. New and saved replies support headings, bold text, lists, blockquotes, tables and highlighted code. Wide tables and code blocks scroll independently.

## Local setup

Use Python 3.12 from the repository root. In PowerShell, skip the first command if you already have a working `.venv`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

- **Chat** requires an [OpenRouter API key](https://openrouter.ai/settings/keys). Set `OPENROUTER_API_KEY` in your private `.env` file. Restart the backend after editing.
- **Indexing** runs locally without a Hugging Face token. A public-read `GITHUB_AUTH` token is optional for higher GitHub request limits. Keep tokens out of source control.
- **Storage** defaults to embedded Qdrant and SQLite. For hosted conversation history, see [Neon cloud memory](#neon-cloud-memory).

The [free Gemma endpoint](https://openrouter.ai/google/gemma-4-31b-it:free) can be rate limited. On an upstream rate limit, the app retries once via the [OpenRouter free router](https://openrouter.ai/openrouter/free) and uses that route for two minutes. The router may send the same context to a different free model. Account limits still apply. Only model IDs ending in `:free` and `openrouter/free` are accepted.

Start the server from the repository root.

```powershell
.\.venv\Scripts\python.exe -m app.main
```

On macOS or Linux use `python3.12 -m venv .venv`, `source .venv/bin/activate`, `python -m pip install -r requirements.txt`, `cp -n .env.example .env`, edit the file and run `python -m app.main`.

Open [the app](http://127.0.0.1:8000/) or [interactive API docs](http://127.0.0.1:8000/docs).

The browser loads markdown-it, Highlight.js and Inter from [local assets](app/frontend/static/vendor). Their licenses are included. No frontend build is required. The renderer disables raw HTML and displays image descriptions without fetching remote images.

## Architecture

```mermaid
flowchart TD
    UI[Browser] --> API[FastAPI]
    API --> GH[PyGithub default branch commit and blobs]
    GH --> Detect[Language detection and ignore rules]
    Detect --> Parse[Tree-sitter or structural fallback]
    Parse --> Chunks[Line ranges and symbol metadata]
    Chunks --> HF[Local BGE embeddings on CPU]
    HF --> Stage[Stage and verify a new generation]
    Stage --> Q[(Qdrant github_code)]
    API --> Scope[Session + project + thread]
    Scope --> DB[(Neon PostgreSQL or SQLite)]
    DB --> Query[Follow-up expansion and query embedding]
    Query --> Search[Filtered top five snippets]
    Q --> Search
    Search --> Model[Gemma or another free model via OpenRouter with numbered evidence]
    Model --> Resolve[Resolve citations from snippet metadata]
    Resolve --> DB
    Resolve --> UI
```

### Discovery and parsing

The loader pins each read to the selected commit, rejects private repositories and incomplete GitHub trees, and skips dependencies, build outputs, symlinks, binary or non-UTF-8 data, generated files and oversized blobs. It applies root and nested `.gitignore` rules on a best-effort basis. An exclusion in a parent file takes precedence over nested exceptions. Unsupported extensions and disabled languages are logged at INFO.

[Language configuration](app/parser/language.py) maps suffixes, common extensionless filenames, shebangs and C/C++ header hints. All 20 languages have separate grammar packages.

| Group | Configuration names | Examples of extracted structures |
| --- | --- | --- |
| Python, Java, C# | `python`, `java`, `csharp` | Classes, methods, decorators, imports, constructors |
| JavaScript, TypeScript | `javascript`, `typescript` | Exports, arrow functions, interfaces, route calls, JSX and TSX |
| C, C++, Go, Rust | `c`, `cpp`, `go`, `rust` | Declarators, structs, enums, implementations |
| PHP, Ruby, Kotlin, Swift | `php`, `ruby`, `kotlin`, `swift` | Classes, modules, functions |
| HTML, CSS, SQL, Shell/Bash | `html`, `css`, `sql`, `bash` | Elements, rules, statements, shell functions |
| JSON, YAML, Markdown | `json`, `yaml`, `markdown` | Pairs, mappings, sections |

CSV and plain text remain available as `csv` and `text` through fallback splitting. A missing grammar or syntax error logs the path and reason. Structural regular expressions supply boundaries in that case. Source lines outside declarations are retained. The chunker keeps complete small declarations, indexes nested names, and splits larger units at child boundaries or overlapping line windows. Oversized lines use recursive character splitting. The default budget estimates 380 tokens from UTF-8 length and lexical units. It is approximate. Embeddings include path and symbol hints.

### README and Markdown retrieval

Markdown chunks follow headings and retain the full heading path in metadata. Short examples and tables stay with their introduction when they fit. Long tables split by rows and carry column names into subsequent chunks. Large fenced examples split by line and keep the opening fence as context. These labels stay outside the cited source. The chunker uses the cached BGE tokenizer when available and estimates sizes before the first model download.

To narrow a search, set the file path filter to `README.md` and the symbol filter to an exact heading such as `Local setup`. Analyze previously indexed repositories once to rebuild their chunks.

### Index and upgrade behavior

`github_code` uses unnamed 384-dimensional cosine vectors for `BAAI/bge-small-en-v1.5`. The app creates a missing collection and checks existing dimensions and distance before writing. An incompatible collection requires a separate compatible database or a deliberate migration. The app never drops the collection.

**Analyze each repository again after switching to local embeddings.** Old unversioned points stay on disk and are excluded from retrieval. The original `owner_repository` project ID is preserved. Each chunk stores `project_id`, `repo_id`, `repo_url`, `commit_sha`, `generation`, `language`, `file_path`, `file_name`, `chunk_type`, `symbol_name`, `symbols`, `imports`, `strategy`, one-based inclusive `start_line` and `end_line`, and original source in `code`.

Matching commit, repository and pipeline settings reuse the active index. Changes trigger a full rebuild. Each batch is written under a fresh generation. A verified count precedes the single active-pointer upsert. Readers filter by project and active generation. Failed staging and old generations are cleaned up on a best-effort basis. An interrupted process or ambiguous write timeout can leave invisible points. Allow space for two generations. Use one indexing process. Concurrent writers on separate hosts require external coordination.

### Memory and grounding

The backend gives each browser a random, HttpOnly, SameSite Strict `rag_session` cookie lasting one year. A hash scopes memory records along with the project ID. Retain the cookie in API clients. Anyone using the same browser profile shares that history. Clearing cookies loses access. This is anonymous session isolation without account login or cross-device recovery.

Each thread stores questions, answers, source references, timestamps and revision. The latest turns provide follow-up context and older turns contribute short extracts to a bounded rolling summary. Rule-based extraction saves selected preferences, decisions, attempted solutions and cited technical findings. Relevant notes can be shared across the same session's threads in one project. Word overlap and preference priority select up to four notes. Technical notes and prior turns from other commits are excluded from model context. Historical entries remain available for review. Clear or delete a thread to remove its history, summary and notes.

Short or referential queries can include the previous topic in the embedding request. Gemma or another free model via OpenRouter receives bounded history and numbered snippets. The prompt prioritizes current source. The server resolves valid numeric references to path and line ranges, discards unknown reference numbers and returns an insufficient-evidence response without a valid citation. This validates reference provenance. It cannot prove every model claim. Semantic top-five retrieval does not build an exhaustive call graph.

## Neon cloud memory

1. Create a Neon project. In the [Neon console](https://console.neon.tech/), choose **Connect**, your database and role, then copy the pooled PostgreSQL connection string. The role needs permission to create the `rag_memory` schema and tables.
2. Stop the backend and install the updated dependencies with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.
3. Set `DATABASE_URL` in your private `.env` to the complete connection string, including its query parameters. Keep it out of the frontend and version control. Leave `MEMORY_DB` pointing to your existing SQLite file.
4. To keep existing conversations, run the migration below **before** starting any new cloud conversations. Skip the migration for an empty account.

```powershell
.\.venv\Scripts\python.exe -m app.migrate_memory
```

The migration reads a snapshot of the local SQLite file, copies all browser sessions and projects, preserves thread IDs and message order, then verifies row counts before committing. It refuses a destination with existing threads. A failed copy rolls back. The local file is unchanged. Conversation owners still need the original browser cookie.

Restart with `.\.venv\Scripts\python.exe -m app.main`. Create a conversation, then check `rag_memory.threads`, `rag_memory.turns` and `rag_memory.notes` in Neon. Only extracted notes appear in the last table. Hosted connections verify the server certificate. If the configured server fails, the API returns 503. To return to the local snapshot, clear `DATABASE_URL` and restart. Changes do not sync between databases. Repository embeddings stay in Qdrant and need no reindexing for this switch.

## Configuration

Existing environment variables take precedence over `.env`. The selected memory backend creates its schema on first use.

| Variable | Purpose |
| --- | --- |
| `GITHUB_AUTH` | Optional GitHub token |
| `EMBED_MODEL_DIR` | Local BGE folder, default `data/bge-small-en-v1.5`. Missing files (`tokenizer.json` and `onnx/model.onnx`) download from the public Hugging Face Hub on first use. Subsequent embeddings run offline. |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | OpenRouter API key and model, default `google/gemma-4-31b-it:free` |
| `QDRANT_PATH` | Embedded storage directory, `data/qdrant` in the example |
| `QDRANT_URL`, `QDRANT_API_KEY` | Server or Cloud connection takes priority over local path. Legacy `Qdrant_URL` and `Qdrant_API_KEY` also work |
| `SUPPORTED_LANGUAGES` | Comma-separated names from the table. Empty enables all |
| `MAX_FILE_BYTES`, `EMBED_BATCH_SIZE` | Defaults of 262144 bytes and 24 documents |
| `DATABASE_URL` | Optional pooled PostgreSQL connection string from Neon. Empty selects SQLite. |
| `MEMORY_DB` | SQLite path, default `data/memory.sqlite3` |
| `RECENT_TURNS`, `MEMORY_BUDGET` | Four recent turns and 3000 UTF-8 bytes of model history by default |
| `COOKIE_SECURE` | Set to `1` behind an HTTPS proxy. HTTPS requests enable it automatically |

## API

| Method and path | Behavior |
| --- | --- |
| `GET /api/health` | Process health only |
| `POST /api/repository` | Accepts `{"repo_url":"https://github.com/owner/repo"}`. Returns project ID, owner, repository, cache status, file and chunk counts and message |
| `POST /api/chat` | Accepts `{"project_id":"owner_repo","query":"Where is validation implemented?"}`. Returns `thread_id`, `answer` and `sources` |
| `GET /api/threads` | List conversations, newest first |
| `POST /api/threads` | Create an empty conversation |
| `GET /api/threads/{tid}` | Read turns, timestamps, citations and summary |
| `DELETE /api/threads/{tid}/memory` | Clear the conversation and keep its ID |
| `DELETE /api/threads/{tid}` | Remove the conversation and its notes |
| `GET /api/memories` | List notes, with optional `q` for relevance ranking |
| `PATCH /api/memories/{nid}` | Update a note using `{"content":"Updated decision"}` |
| `DELETE /api/memories/{nid}` | Remove a note |

Supply `?project_id=owner_repo` on every thread and memory endpoint. Pass the returned `thread_id` in the next chat body to continue. Omitting it starts a new thread. Optional exact filters are `language`, `file_name`, `file_path` and `symbol_name`. A missing project requires selection and a mismatched thread returns 404.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\python.exe -m pytest -q
node --check app/frontend/static/app.js
```

For the optional PostgreSQL migration and rollback tests, install `pgserver` in the test environment. These tests use a disposable local server without your Neon credentials.

For the optional headless UI test, install Google Chrome and run `.\.venv\Scripts\python.exe -m pip install playwright` before pytest. The browser test checks mobile table scrolling, formatting in reopened chats, code examples and unsafe markup. The suite uses fixture blobs, mocked external providers, real grammar libraries, local Qdrant and temporary SQLite. It exercises failed updates, isolation, restart persistence, citation resolution and conversation management. Server-side payload index behavior and hosted model quality require separate live validation.

## Vercel model cache

The Vercel function uses `/tmp/bge-small-en-v1.5` for model files and `/tmp/huggingface` for Hub caches. Leave `EMBED_MODEL_DIR` unset or specify a directory under `/tmp`. The app redirects relative or deployment-directory settings to scratch storage. Local runs still use `data/bge-small-en-v1.5` by default.

Use hosted `QDRANT_URL`, `QDRANT_API_KEY` and `DATABASE_URL` for durable storage. A cold instance may download the model again. After deploying, test indexing a small repository and asking a question since the health endpoint does not load the model.

## Deployment constraints

Keep `data/` private and persistent. Embedded Qdrant requires one process per storage directory. The existing `api/index.py` adapter remains, but ephemeral serverless storage cannot provide durable SQLite history. Use a persistent host for this configuration. Large repositories can hit GitHub quotas, memory limits and request timeouts because indexing is synchronous. Protect public deployments with authentication and request limits. Source snippets, questions and relevant history go to Gemma or another free model via OpenRouter for answer generation. Avoid submitting secrets.
