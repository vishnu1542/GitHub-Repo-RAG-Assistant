"""Pack Markdown blocks without adding synthetic lines to cited text."""

import logging
import os
from functools import lru_cache
from pathlib import Path

from langchain_core.documents import Document

from app.parser.parser import Span

log = logging.getLogger(__name__)
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


@lru_cache(maxsize=2)
def _tokenizer(path):
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.truncation = None
    return tokenizer.compile()


def _length_function(estimate):
    path = (
        Path(os.getenv("EMBED_MODEL_DIR", "data/bge-small-en-v1.5")) / "tokenizer.json"
    )
    if path.is_file():
        tokenizer = _tokenizer(path)
        return lambda text: max(1, len(tokenizer.encode(text).ids) - 2)
    log.info(
        "Using estimated Markdown sizes until the local BGE tokenizer is available"
    )
    return estimate


def _split_block(lines, start, end, budget, count, kind):
    """Only oversized blocks reach here. Prefer whole lines and preserve source offsets."""
    i = start
    while i < end:
        stop = i
        used = 0
        while stop < end:
            cost = count(lines[stop])
            if used + cost > budget:
                break
            used += cost
            stop += 1
        if stop == i:
            line = lines[i]
            while line:
                # Bound the search even for minified single-line examples.
                lo, hi = 1, min(len(line), budget * 8)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if count(line[:mid]) <= budget:
                        lo = mid
                    else:
                        hi = mid - 1
                cut = lo
                if cut < len(line):
                    cut = (
                        max(line.rfind(sep, lo // 2, lo) for sep in (". ", "! ", "? "))
                        + 1
                        or line.rfind(" ", lo // 2, lo) + 1
                        or lo
                    )
                yield i, i + 1, line[:cut]
                line = line[cut:]
            i += 1
            continue
        if kind == "fenced_code_block" and stop == end - 1 and stop > i + 1:
            stop -= 1
        yield i, stop, "\n".join(lines[i:stop])
        i = stop


def _blocks_with_gaps(blocks, lines, budget, count):
    cursor = 0
    for block in blocks:
        if any(line.strip() for line in lines[cursor : block.start]):
            yield Span(cursor, block.start, "paragraph", "")
        # Long reference tables mix unrelated keys. Group rows with their
        # neighbours and keep the column names as context on continuations.
        if (
            block.kind == "pipe_table"
            and block.stop - block.start > 4
            and count("\n".join(lines[block.start : block.stop])) > budget * 3 // 4
        ):
            first = block.start
            used = 0
            for i in range(first, block.stop):
                used += count(lines[i])
                if used >= budget // 2 and i >= block.start + 2 and block.stop - i > 2:
                    yield Span(first, i + 1, "pipe_table", lines[block.start][:160])
                    first, used = i + 1, 0
            yield Span(first, block.stop, "pipe_table", lines[block.start][:160])
        else:
            yield block
        cursor = block.stop
    if any(line.strip() for line in lines[cursor:]):
        yield Span(cursor, len(lines), "paragraph", "")


def markdown_documents(file, blocks, strategy, budget, estimate):
    lines = file["code"].split("\n")
    count = _length_function(estimate)
    headings = {}
    start = end = used = 0

    def document(first, last, text=None, context=""):
        titles = list(headings.values())
        return Document(
            page_content=text if text is not None else "\n".join(lines[first:last]),
            metadata={
                "file_path": file["path"],
                "file_name": file["file_name"],
                "language": "markdown",
                "type": "section",
                "chunk_type": "section",
                "start_line": first + 1,
                "end_line": last,
                "strategy": strategy,
                "symbol_name": titles[-1] if titles else "",
                "symbols": titles,
                "heading_path": titles,
                "block_context": context,
            },
        )

    blocks = list(_blocks_with_gaps(blocks, lines, budget, count))
    for index, block in enumerate(blocks):
        first, last = block.start, block.stop
        while last > first and not lines[last - 1].strip():
            last -= 1
        if first >= last:
            continue
        heading = block.kind in HEADINGS
        cost = count("\n".join(lines[first:last]))
        # Reserve room for an example or table immediately after its introduction.
        reserve = 0
        if block.kind == "paragraph" and index + 1 < len(blocks):
            following = blocks[index + 1]
            if following.kind in ("fenced_code_block", "pipe_table"):
                extra = count("\n".join(lines[following.start : following.stop]))
                if extra + cost <= budget:
                    reserve = extra
        child_heading = (
            heading
            and index > 0
            and blocks[index - 1].kind in HEADINGS
            and block.kind > blocks[index - 1].kind
        )
        if end > start and (
            (heading and not child_heading) or used + cost + reserve > budget
        ):
            yield document(start, end)
            start = end = used = 0
        if heading:
            level = int(block.kind[1])
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = block.name
        if cost > budget:
            context = (
                (block.name or lines[first][:160])
                if block.kind in ("fenced_code_block", "pipe_table")
                else ""
            )
            for a, b, text in _split_block(
                lines, first, last, budget, count, block.kind
            ):
                if text.strip():
                    yield document(a, b, text, context)
            continue
        if start == end:
            start = first
        end = last
        used += cost
        if block.kind in ("fenced_code_block", "pipe_table"):
            yield document(start, end, context=block.name)
            start = end = used = 0
    if end > start:
        yield document(start, end)
