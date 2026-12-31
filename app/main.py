import hashlib
import logging
import os
from pathlib import Path
from threading import Lock

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from github import GithubException, UnknownObjectException
from openai import (
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
)
from pydantic import BaseModel, Field

from app.chunker.chunker import parse_and_chunk_files
from app.conversations import identity, router
from app.embeddings.embedding import LocalEmbedder
from app.github_repo_loader.repo_loader import GitHubRepoLoader
from app.memory import Memory
from app.parser.language import enabled
from app.retrieval.retriever import Retriever
from app.vector_store.vector_store import store

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR / "frontend"
load_dotenv()
log = logging.getLogger(__name__)
index_lock = Lock()

app = FastAPI(
    title="GitHub Code Assistance",
    description="Ask questions about public GitHub repositories using the existing RAG pipeline.",
    version="2.0.0",
)

app.include_router(router)
templates = Jinja2Templates(directory=str(FRONTEND_DIR / "templates"))
# Give each release a distinct browser cache key for its styles and scripts.
static_dir = FRONTEND_DIR / "static"
asset_hash = hashlib.sha256()
for asset in sorted(static_dir.rglob("*")):
    if asset.suffix in {".js", ".css"}:
        asset_hash.update(asset.read_bytes())
templates.env.globals["asset_version"] = asset_hash.hexdigest()[:16]
app.mount(
    "/static",
    StaticFiles(directory=str(static_dir)),
    name="static",
)


class RepositoryRequest(BaseModel):
    repo_url: str = Field(..., min_length=1)


class RepositoryResponse(BaseModel):
    project_id: str
    repository: str
    owner: str
    already_exists: bool
    indexed_files: int = 0
    chunks: int = 0
    message: str


class ChatRequest(BaseModel):
    project_id: str = Field(..., min_length=1)
    query: str = Field(min_length=1, max_length=4000, pattern=r"\S")
    thread_id: str | None = None
    language: str | None = None
    file_name: str | None = None
    file_path: str | None = None
    symbol_name: str | None = None


class Source(BaseModel):
    language: str
    symbol_name: str
    commit_sha: str
    file_name: str | None = None
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None


class ChatResponse(BaseModel):
    thread_id: str
    answer: str
    sources: list[Source]


class HealthResponse(BaseModel):
    status: str
    app: str


def index_repository(repo_url: str) -> RepositoryResponse:
    try:
        with index_lock:
            loader = GitHubRepoLoader()
            target = loader.get_repositories(repo_url)
            project = f"{target.owner.login}_{target.name}"
            sha = target.get_branch(target.default_branch).commit.sha
            revision = {
                "commit_sha": sha,
                "repo_url": target.html_url,
                "repo_id": target.id,
                "pipeline": "4-markdown-blocks",
                "languages": sorted(enabled()),
                "max_bytes": int(os.getenv("MAX_FILE_BYTES", "262144")),
            }
            index = store()
            current = index.current(project)
            cached = bool(
                current and all(current.get(k) == v for k, v in revision.items())
            )
            files, docs = [], []
            if not cached:
                files = loader.load_repository(target, sha)
                docs = parse_and_chunk_files(files)
                if not docs:
                    raise HTTPException(422, "No indexable files found.")
                index.publish(project, revision, docs, LocalEmbedder())
            return RepositoryResponse(
                project_id=project,
                repository=target.name,
                owner=target.owner.login,
                already_exists=cached,
                indexed_files=len(files),
                chunks=current["chunks"] if cached else len(docs),
                message="Repository already indexed."
                if cached
                else "Repository indexed successfully.",
            )
    except UnknownObjectException as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unable to access this repository. Check that the URL is correct and the repository is public.",
        ) from exc
    except GithubException as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub returned an error while loading the repository.",
        ) from exc
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository URL, inaccessible repository or incomplete GitHub file list.",
        ) from exc
    except Exception as exc:
        log.exception("Repository indexing failed")
        raise HTTPException(
            502, "Indexing failed. Check the backend configuration and service logs."
        ) from exc


def answer_question(request: ChatRequest, owner: str):
    if not os.getenv("OPENROUTER_API_KEY", "").strip():
        raise HTTPException(
            503, "Set OPENROUTER_API_KEY in .env and restart the server."
        )
    project = request.project_id
    memory = Memory(owner, project)
    index = store()
    current = index.current(project)
    if not current:
        raise HTTPException(404, "Select and analyze the repository first.")
    tid = request.thread_id
    sha = current["commit_sha"]
    search, history = memory.context(tid, request.query, sha)
    filters = request.model_dump(
        include={"file_name", "file_path", "language", "symbol_name"}
    )
    docs = Retriever(index.client, LocalEmbedder()).retrieve(
        search, project, current["active"], **filters
    )
    sources = []
    answer = "I could not find relevant code in this repository for that question."
    if docs:
        from app.llm.assistance import CodeAssistant

        answer, used = CodeAssistant().generate_answer(request.query, docs, history)
        for i in used:
            source = Source(**docs[i].metadata)
            if source not in sources:
                sources.append(source)
    tid = tid or memory.create()
    memory.save(tid, request.query, answer, [s.model_dump() for s in sources], sha)
    return ChatResponse(thread_id=tid, answer=answer, sources=sources)


@app.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "index.html", headers={"Cache-Control": "no-cache"}
    )


@app.get("/api/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok", app="GitHub Code Assistance")


@app.post("/api/repository", response_model=RepositoryResponse)
def create_repository(request: RepositoryRequest) -> RepositoryResponse:
    return index_repository(request.repo_url)


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest, owner: str = Depends(identity)) -> ChatResponse:
    try:
        return answer_question(request, owner)
    except (AuthenticationError, PermissionDeniedError) as exc:
        if (
            isinstance(exc, PermissionDeniedError)
            and "management key" in exc.message.lower()
        ):
            raise HTTPException(
                403,
                "OpenRouter management keys cannot run chat. Create a standard API key "
                "at https://openrouter.ai/settings/keys, replace OPENROUTER_API_KEY "
                "in .env and restart the backend.",
            ) from exc
        raise HTTPException(
            503, "Check your OpenRouter API key and model permissions."
        ) from exc
    except RateLimitError as exc:
        raise HTTPException(
            429, "OpenRouter rate or quota limit reached. Try again later."
        ) from exc
    except APITimeoutError as exc:
        raise HTTPException(504, "OpenRouter timed out. Try again.") from exc
    except APIStatusError as exc:
        if exc.status_code in (404, 502, 503):
            raise HTTPException(
                503,
                "OpenRouter model unavailable. Retry later or check OPENROUTER_MODEL and your provider settings.",
            ) from exc
        raise HTTPException(
            502,
            "OpenRouter rejected the chat request. Check the model and account settings.",
        ) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("Answer generation failed")
        raise HTTPException(
            502, "Unable to answer. Check the backend service logs."
        ) from exc


def main() -> None:
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
