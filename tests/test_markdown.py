from pathlib import Path

import pytest

from app.chunker.chunker import CodeChunk
from app.parser import parser
from app.parser.parser import CodeParser


def markdown(text, budget=380):
    file = {
        "language": "markdown",
        "path": "README.md",
        "file_name": "README.md",
        "code": text,
    }
    return list(CodeChunk(budget=budget).documents(file, CodeParser()))


def check_lines(text, docs):
    lines = text.split("\n")
    seen = []
    for doc in docs:
        first, stop = doc.metadata["start_line"] - 1, doc.metadata["end_line"]
        assert doc.page_content == "\n".join(lines[first:stop])
        seen.extend(i for i in range(first, stop) if lines[i].strip())
    assert seen == [i for i, line in enumerate(lines) if line.strip()]


def test_nested_sections_and_examples():
    text = """Guide 🌱
========

## Setup

### Linux
Run this example.

~~~bash
# not a heading
echo ok
~~~

### Windows
Use PowerShell.

## Usage
- Start
- Stop"""
    docs = markdown(text)
    check_lines(text, docs)
    linux = next(d for d in docs if "echo ok" in d.page_content)
    assert linux.metadata["heading_path"] == ["Guide 🌱", "Setup", "Linux"]
    assert (
        "Run this example" in linux.page_content
        and linux.page_content.count("~~~") == 2
    )
    assert docs[-2].metadata["heading_path"] == ["Guide 🌱", "Setup", "Windows"]
    assert docs[-1].metadata["heading_path"] == ["Guide 🌱", "Usage"]


def test_table_groups_keep_header_context():
    text = "# Settings\n\n| Name | Value |\n| --- | --- |\n" + "".join(
        f"| KEY_{i} | Sample value {i} |\n" for i in range(60)
    )
    docs = markdown(text, 100)
    check_lines(text, docs)
    assert len(docs) > 2
    for d in docs:
        assert d.metadata["block_context"] == "| Name | Value |"
        assert d.metadata["symbol_name"] == "Settings"


def test_long_code_and_long_line():
    text = "## Commands\n\n~~~bash\n" + "echo test\n" * 120 + "~~~"
    docs = markdown(text, 64)
    check_lines(text, docs)
    assert all(d.page_content.strip() != "~~~" for d in docs)
    assert docs[-1].metadata["block_context"] == "~~~bash"
    line = "a long paragraph about a package. " * 150
    parts = markdown(line, 64)
    assert len(parts) > 1
    assert "".join(d.page_content for d in parts) == line
    assert all(d.metadata["start_line"] == d.metadata["end_line"] == 1 for d in parts)


def test_markdown_fallback(monkeypatch, tmp_path, caplog):
    def unavailable(_):
        raise ImportError("missing grammar")

    monkeypatch.setattr(parser, "grammar", unavailable)
    monkeypatch.setenv("EMBED_MODEL_DIR", str(tmp_path))
    text = "# Demo\n\n~~~bash\n# inline comment\n\nrun\n~~~\n\n## Help\nMore"
    docs = markdown(text)
    check_lines(text, docs)
    assert len(docs) == 2 and docs[0].metadata["symbols"] == ["Demo"]
    assert docs[0].metadata["strategy"] == "structural"
    assert "missing grammar" in caplog.text


def test_readme_retrieval(monkeypatch):
    from app.embeddings.embedding import LocalEmbedder

    if not Path("data/bge-small-en-v1.5/onnx/model.onnx").is_file():
        pytest.skip("Requires the cached BGE model")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("EMBED_MODEL_DIR", "data/bge-small-en-v1.5")
    text = Path("README.md").read_text(encoding="utf8")
    docs = markdown(text)
    check_lines(text, docs)
    assert all(d.page_content.strip() != "```" for d in docs)
    embedder = LocalEmbedder()
    vectors = embedder.embed_documents(docs)
    for question, expected in [
        ("Show the architecture diagram", "flowchart TD"),
        ("What languages are supported?", "C++, Go, Rust"),
        ("What is the memory budget setting?", "MEMORY_BUDGET"),
        (
            "How do I install dependencies on Windows?",
            "pip install -r requirements.txt",
        ),
        ("How do I delete a conversation via the API?", "DELETE /api/threads/{tid}"),
    ]:
        query = embedder.embed_query(question)
        ranked = sorted(
            range(len(docs)),
            key=lambda i: sum(x * y for x, y in zip(query, vectors[i], strict=True)),
            reverse=True,
        )
        assert any(expected in docs[i].page_content for i in ranked[:3]), question
