import base64
import logging
import os
import re
from pathlib import PurePosixPath
from urllib.parse import urlparse

from github import Auth, Github
from pathspec import GitIgnoreSpec

from app.parser.language import BY_SUFFIX, GENERATED, IGNORE_DIRS, detect

log = logging.getLogger(__name__)


class GitHubRepoLoader:
    def __init__(self):
        token = os.getenv("GITHUB_AUTH")
        self.github = Github(auth=Auth.Token(token) if token else None, timeout=30)

    def get_repositories(self, repo_url):
        url = urlparse(repo_url.strip())
        if (
            url.scheme not in ("https", "http")
            or url.netloc.lower() != "github.com"
            or not re.fullmatch(r"/[\w-]+/[\w.-]+/?", url.path)
        ):
            raise ValueError(
                "Enter a GitHub repository URL with owner and repository name."
            )
        repo = self.github.get_repo(url.path.strip("/").removesuffix(".git"))
        if repo.private or repo.visibility != "public":
            raise ValueError("Only public repositories are supported.")
        return repo

    def load_repository(self, repo, sha):
        tree = repo.get_git_tree(sha, recursive=True)
        if tree.truncated:
            raise ValueError("GitHub truncated the file list. Index unchanged.")
        limit = int(os.getenv("MAX_FILE_BYTES", "262144"))
        entries = [
            x
            for x in tree.tree
            if x.type == "blob"
            and x.mode != "120000"
            and 0 < x.size <= limit
            and not IGNORE_DIRS.intersection(x.path.lower().split("/")[:-1])
        ]

        def read(item):
            raw = base64.b64decode(repo.get_git_blob(item.sha).content)
            if len(raw) != item.size:
                raise RuntimeError("Incomplete GitHub blob")
            if b"\0" not in raw:
                try:
                    return raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    pass
            log.info("Skipping binary or non-UTF8 file %s", item.path)
            return ""

        ignores = {}
        for item in entries:
            if PurePosixPath(item.path).name == ".gitignore":
                ignores[item.path.rpartition("/")[0]] = GitIgnoreSpec.from_lines(
                    read(item).splitlines()
                )

        files = []
        for item in entries:
            path = PurePosixPath(item.path)
            if path.name == ".gitignore" or GENERATED.search(path.name):
                continue
            if path.suffix and path.suffix.lower() not in BY_SUFFIX:
                log.info("Unsupported extension %s", item.path)
                continue
            if any(
                spec.match_file(item.path.removeprefix(folder + "/"))
                for folder, spec in ignores.items()
                if not folder or item.path.startswith(folder + "/")
            ):
                continue
            code = read(item)
            if not code.strip() or re.search(
                r"@generated|auto-generated|generated .*do not edit|^version https://git-lfs",
                code[:500],
                re.IGNORECASE,
            ):
                continue
            language = detect(item.path, code)
            if not language:
                log.info("Disabled or unknown language %s", item.path)
                continue
            files.append(
                {
                    "language": language,
                    "path": item.path,
                    "file_name": path.name,
                    "code": code,
                }
            )
        return files
