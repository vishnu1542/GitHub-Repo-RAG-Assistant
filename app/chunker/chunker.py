import logging
import re
from bisect import bisect_right
from itertools import accumulate, pairwise

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.chunker.markdown import markdown_documents
from app.parser.parser import CodeParser

log = logging.getLogger(__name__)


def estimate(text):
    return max(len(text.encode()) // 3, len(re.findall(r"\w+|[^\w\s]", text)), 1)


class CodeChunk:
    def __init__(self, budget=380, count=estimate):
        self.budget = budget
        self.count = count
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=budget,
            chunk_overlap=budget // 10,
            length_function=count,
            separators=["; ", ", ", " ", ""],
            strip_whitespace=False,
        )

    def documents(self, file, parser):
        code, lang, path = file["code"], file["language"], file["path"]
        spans, strategy = parser.parse(code, lang, path)
        if lang == "markdown":
            yield from markdown_documents(
                file, spans, strategy, self.budget, self.count
            )
            return
        lines = code.split("\n")
        costs = [0, *accumulate(self.count(line) + 1 for line in lines)]
        # Partition on declarations and gaps. Keep nested names searchable even
        # when their entire enclosing class fits into a single chunk.
        cuts = {0, len(lines)}
        imports = [lines[s.start].strip()[:100] for s in spans if s.kind == "import"][
            :5
        ]
        protected_until = 0
        for s in spans:
            if s.start < protected_until or s.kind == "import":
                continue
            cuts.add(s.start)
            cuts.add(s.stop)
            if costs[s.stop] - costs[s.start] <= self.budget:
                protected_until = s.stop
        boundaries = sorted(cuts)
        active = []
        pending = iter(spans)
        nxt = next(pending, None)
        for start, end in pairwise(boundaries):
            active = [s for s in active if s.stop > start]
            while nxt and nxt.start < end:
                active.append(nxt)
                nxt = next(pending, None)
            while start < end:
                stop = min(
                    end,
                    max(start + 1, bisect_right(costs, costs[start] + self.budget) - 1),
                )
                if stop < end:
                    stop = next(
                        (
                            i
                            for i in range(stop, start + (stop - start) // 2, -1)
                            if not lines[i - 1].strip()
                        ),
                        stop,
                    )
                while stop > start + 1 and not lines[stop - 1].strip():
                    stop -= 1
                text = "\n".join(lines[start:stop])
                relevant = [s for s in active if s.start < stop and s.stop > start]
                primary = next(
                    (
                        s
                        for s in reversed(relevant)
                        if s.kind != "route" and s.start <= start and s.stop >= stop
                    ),
                    None,
                )
                symbols = list(dict.fromkeys(s.name for s in relevant if s.name))
                kind = primary.kind if primary else "module"
                pieces = [text]
                if self.count(text) > self.budget:
                    log.info("Recursive split path=%s line=%d", path, start + 1)
                    pieces = self.splitter.split_text(text)
                for part in pieces:
                    if part.strip():
                        yield Document(
                            page_content=part,
                            metadata={
                                "file_name": file["file_name"],
                                "file_path": path,
                                "start_line": start + 1,
                                "end_line": stop,
                                "language": lang,
                                "chunk_type": kind,
                                "type": kind,
                                "symbol_name": primary.name if primary else "",
                                "symbols": symbols,
                                "strategy": strategy,
                                "imports": imports,
                            },
                        )
                start = (
                    stop - 1
                    if stop < end
                    and stop > start + 2
                    and lines[stop - 1].strip()
                    and costs[stop] - costs[stop - 1] < 40
                    else stop
                )
                while start < end and not lines[start].strip():
                    start += 1


def parse_and_chunk_files(files):
    parser = CodeParser()
    chunker = CodeChunk()
    return [doc for file in files for doc in chunker.documents(file, parser)]
