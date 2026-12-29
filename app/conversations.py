import hashlib
import os
import re
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from app.memory import Memory

router = APIRouter(prefix="/api")


def identity(request: Request, response: Response):
    token = request.cookies.get("rag_session", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        token = secrets.token_urlsafe(32)
        response.set_cookie(
            "rag_session",
            token,
            max_age=31536000,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https" or os.getenv("COOKIE_SECURE") == "1",
        )
    response.headers["Cache-Control"] = "private, no-store"
    return hashlib.sha256(token.encode()).hexdigest()


def scoped(project_id: str, owner: str = Depends(identity)):
    return Memory(owner, project_id)


ScopedMemory = Annotated[Memory, Depends(scoped)]


@router.get("/threads")
def threads(memory: ScopedMemory):
    return memory.threads()


@router.post("/threads")
def create(memory: ScopedMemory):
    return {"thread_id": memory.create()}


@router.get("/threads/{tid}")
def history(tid: str, memory: ScopedMemory):
    return memory.history(tid)


@router.delete("/threads/{tid}")
def delete(tid: str, memory: ScopedMemory):
    memory.clear(tid, delete=True)
    return {"deleted": True}


@router.delete("/threads/{tid}/memory")
def clear(tid: str, memory: ScopedMemory):
    memory.clear(tid)
    return {"cleared": True}


@router.get("/memories")
def memories(memory: ScopedMemory, q: str = ""):
    return memory.notes(q)


class Edit(BaseModel):
    content: str = Field(min_length=1, max_length=500, pattern=r"\S")


@router.patch("/memories/{nid}")
def update(nid: str, edit: Edit, memory: ScopedMemory):
    memory.edit(nid, edit.content)
    return {"updated": True}


@router.delete("/memories/{nid}")
def remove(nid: str, memory: ScopedMemory):
    memory.edit(nid)
    return {"deleted": True}
