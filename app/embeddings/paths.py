"""Use writable scratch storage on Vercel and persistent paths locally."""

import os
from pathlib import Path

TEMP_ROOT = Path("/tmp")
MODEL_FOLDER = "bge-small-en-v1.5"


def serverless():
    return (
        os.getenv("VERCEL") == "1"
        or bool(os.getenv("LAMBDA_TASK_ROOT"))
        or Path(__file__).is_relative_to("/var/task")
    )


def model_directory():
    configured = os.getenv("EMBED_MODEL_DIR", "").strip()
    if not serverless():
        return Path(configured) if configured else Path("data") / MODEL_FOLDER
    # An old relative setting resolves inside the read-only deployment bundle.
    path = Path(configured)
    if path.is_relative_to(TEMP_ROOT) and ".." not in path.parts:
        return path
    return TEMP_ROOT / MODEL_FOLDER


def configure_hub_cache():
    if serverless():
        home = TEMP_ROOT / "huggingface"
        os.environ["HF_HOME"] = str(home)
        os.environ["HF_HUB_CACHE"] = str(home / "hub")
        os.environ["HF_XET_CACHE"] = str(home / "xet")
