import os
import re
from pathlib import PurePosixPath

EXTENSIONS = {
    "python": "py pyi pyw",
    "java": "java",
    "javascript": "js jsx mjs cjs",
    "typescript": "ts tsx mts cts",
    "c": "c h",
    "cpp": "cpp cc cxx hpp hxx hh ipp",
    "csharp": "cs csx",
    "go": "go",
    "rust": "rs",
    "php": "php phtml",
    "ruby": "rb rake gemspec",
    "kotlin": "kt kts",
    "swift": "swift",
    "html": "html htm",
    "css": "css",
    "sql": "sql ddl",
    "bash": "sh bash",
    "json": "json jsonl",
    "yaml": "yaml yml",
    "markdown": "md markdown mdx",
    "csv": "csv",
    "text": "txt",
}
BY_SUFFIX = {
    "." + ext: lang
    for lang, extensions in EXTENSIONS.items()
    for ext in extensions.split()
}
IGNORE_DIRS = {
    ".git",
    "node_modules",
    "vendor",
    "deps",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
    "target",
    "coverage",
    ".next",
    ".gradle",
    "bin",
    "obj",
    "out",
    ".cache",
    "third_party",
}
GENERATED = re.compile(
    r"(\.min\.|\.generated\.|\.g\.cs$|\.pb\.go$|_pb2\.py$|(?:package-lock|composer\.lock|pnpm-lock|npm-shrinkwrap)\b)",
    re.IGNORECASE,
)


def enabled():
    names = os.getenv("SUPPORTED_LANGUAGES", "")
    return {s.strip().lower() for s in names.split(",")} if names else set(EXTENSIONS)


def detect(path, code):
    file = PurePosixPath(path)
    lang = BY_SUFFIX.get(file.suffix.lower())
    if file.suffix == ".C" or (
        file.suffix == ".h" and re.search(r"\b(namespace|class|template)\b|std::", code)
    ):
        lang = "cpp"
    if not file.suffix:
        lang = {
            "Gemfile": "ruby",
            "Rakefile": "ruby",
            "README": "markdown",
            ".bashrc": "bash",
        }.get(file.name)
        if code.startswith("#!"):
            match = re.search(
                r"\b(python|ruby|node|bash|sh|php)[\d.]*\b", code.split("\n", 1)[0]
            )
            if match:
                lang = {"node": "javascript", "sh": "bash"}.get(match[1], match[1])
    return lang if lang in enabled() else None


STRUCTURE = {
    "python": r"(?:async\s+)?(?:def|class)\s+|@",
    "sql": r"(?:create\s+(?:or\s+replace\s+)?(?:table|view|function|procedure|index)\s+|select\b|with\s+|insert into\s+|update\s+)",
    "swift": r".*?\b(?:func|struct|protocol|class|enum|extension)\s+",
    "kotlin": r".*?\b(?:fun|class|interface|object)\s+",
    "yaml": r"(?:---|(?=[\w.-]+:))",
    "json": r'"(?=[^"]+":)',
    "bash": r"(?:function\s+|(?=\w+\s*\(\)))",
    "ruby": r"(?:def|class|module)\s+",
    "go": r"(?:func|type)\s+",
    "rust": r"(?:pub\s+)?(?:fn|impl|struct|enum|trait)\s+",
    "html": r"<",
    "css": r"(?=[.#\w-]+.*\{)",
}
