"""Self-Contained Hybrid RAG Agent — zero heavy ML dependencies required.

Implements a complete local RAG pipeline using Python stdlib only:
  1. Markdown/text section-aware chunking with overlap
  2. Hybrid scoring combining BM25 + normalized TF-IDF cosine similarity
  3. Grounded Logicore Agent that retrieves cited chunks before answering
  4. Multi-provider support (azure, gemini, groq, ollama)

Run:
    python examples/04_rag/local_rag_agent.py --provider gemini --docs docs/
    python examples/04_rag/local_rag_agent.py --provider azure --docs docs/ --prompt "How does PersistentMemory avoid disk writes when unattached?"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from examples._common import add_provider_args, create_configured_agent

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "can", "will", "into",
    "its", "use", "using", "used", "about", "when", "what", "how", "why",
}


def _tokenize(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9_]+", (text or "").lower()) if len(t) > 1 and t not in _STOPWORDS]


@dataclass
class Chunk:
    chunk_id: str
    source: str
    heading: str
    text: str
    tokens: List[str]


class HybridLocalIndex:
    """In-memory BM25 + TF-IDF cosine hybrid index for local documentation/knowledge bases."""

    def __init__(self, chunk_chars: int = 900, overlap_chars: int = 120):
        self.chunk_chars = chunk_chars
        self.overlap_chars = overlap_chars
        self.chunks: List[Chunk] = []
        self._df: Counter[str] = Counter()
        self._avg_len: float = 1.0

    def ingest_directory(self, docs_dir: Path) -> int:
        self.chunks.clear()
        self._df.clear()
        patterns = ("*.md", "*.txt", "*.rst")
        files: List[Path] = []
        for pat in patterns:
            files.extend(sorted(docs_dir.rglob(pat)))

        for fp in files:
            try:
                content = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = str(fp.relative_to(docs_dir))
            for idx, (heading, body) in enumerate(self._split_markdown(content)):
                text = body.strip()
                if len(text) < 30:
                    continue
                tokens = _tokenize(f"{heading} {text}")
                if not tokens:
                    continue
                self.chunks.append(
                    Chunk(
                        chunk_id=f"{rel}#c{idx}",
                        source=rel,
                        heading=heading,
                        text=text[: self.chunk_chars],
                        tokens=tokens,
                    )
                )

        total_len = 0
        for ch in self.chunks:
            total_len += len(ch.tokens)
            for term in set(ch.tokens):
                self._df[term] += 1
        self._avg_len = (total_len / len(self.chunks)) if self.chunks else 1.0
        return len(self.chunks)

    def _split_markdown(self, content: str) -> List[tuple[str, str]]:
        sections: List[tuple[str, str]] = []
        heading = "Document"
        buf: List[str] = []
        for line in content.splitlines():
            if line.startswith("#"):
                if buf:
                    sections.extend(self._window_section(heading, "\n".join(buf)))
                    buf = []
                heading = line.lstrip("#").strip() or "Section"
            else:
                buf.append(line)
        if buf:
            sections.extend(self._window_section(heading, "\n".join(buf)))
        return sections

    def _window_section(self, heading: str, body: str) -> List[tuple[str, str]]:
        if len(body) <= self.chunk_chars:
            return [(heading, body)]
        out: List[tuple[str, str]] = []
        step = max(1, self.chunk_chars - self.overlap_chars)
        for start in range(0, len(body), step):
            out.append((heading, body[start : start + self.chunk_chars]))
            if start + self.chunk_chars >= len(body):
                break
        return out

    def search(self, query: str, top_k: int = 4) -> List[Dict[str, object]]:
        q_tokens = _tokenize(query)
        if not q_tokens or not self.chunks:
            return []

        n_docs = len(self.chunks)
        k1, b = 1.5, 0.75
        q_tf = Counter(q_tokens)

        scored = []
        for ch in self.chunks:
            d_tf = Counter(ch.tokens)
            dl = len(ch.tokens)
            bm25 = 0.0
            dot = 0.0
            d_norm_sq = 0.0
            for term, tf in d_tf.items():
                idf = math.log((n_docs - self._df[term] + 0.5) / (self._df[term] + 0.5) + 1.0)
                w_d = tf * idf
                d_norm_sq += w_d * w_d
                if term in q_tf:
                    bm25 += idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * dl / self._avg_len))
                    dot += w_d * (q_tf[term] * idf)
            q_norm_sq = sum(
                (cnt * math.log((n_docs - self._df.get(t, 0) + 0.5) / (self._df.get(t, 0) + 0.5) + 1.0)) ** 2
                for t, cnt in q_tf.items()
            )
            cosine = (dot / (math.sqrt(d_norm_sq) * math.sqrt(q_norm_sq))) if d_norm_sq and q_norm_sq else 0.0
            hybrid = 0.7 * bm25 + 0.3 * (cosine * 10.0)
            if hybrid > 0:
                scored.append((hybrid, bm25, cosine, ch))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "chunk_id": ch.chunk_id,
                "source": ch.source,
                "heading": ch.heading,
                "score": round(hybrid, 4),
                "bm25": round(bm25, 4),
                "cosine": round(cosine, 4),
                "excerpt": ch.text,
            }
            for hybrid, bm25, cosine, ch in scored[:top_k]
        ]


async def run(provider: str, model: Optional[str], docs_dir: Path, prompt: Optional[str]) -> None:
    index = HybridLocalIndex()
    count = index.ingest_directory(docs_dir)
    print(f"[local-rag] indexed {count} chunks from {docs_dir}")

    def search_knowledge_base(query: str, top_k: int = 4) -> str:
        """Retrieve the most relevant grounded documentation chunks using hybrid BM25 + TF-IDF search."""
        hits = index.search(query, top_k=max(1, min(int(top_k), 8)))
        return json.dumps({"query": query, "results": hits})

    agent = create_configured_agent(
        provider=provider,
        model=model,
        tools=[search_knowledge_base],
        allow_tools={"search_knowledge_base"},
        system_prompt=(
            "You are a grounded documentation assistant. "
            "Always call search_knowledge_base first, answer ONLY from retrieved excerpts, "
            "and cite chunk_id values in brackets (e.g. [getting-started.md#c0]). "
            "If the knowledge base does not contain the answer, say so explicitly."
        ),
    )
    print(f"[local-rag] provider={provider} model={agent.model_name}")

    if prompt:
        print(f"\n{await agent.chat(prompt, session_id='rag-oneshot')}\n")
        return

    print("Ask questions about your docs. Type 'quit' to exit.\n")
    while True:
        try:
            msg = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not msg or msg.lower() in {"quit", "exit"}:
            break
        print(f"\nRAG Agent: {await agent.chat(msg, session_id='rag-repl')}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Logicore Self-Contained Hybrid RAG Agent")
    add_provider_args(parser, default_provider="gemini")
    parser.add_argument(
        "--docs",
        type=Path,
        default=Path(__file__).resolve().parent.parent.parent / "docs",
        help="Directory of markdown/text documents to index (default: repo docs/)",
    )
    args = parser.parse_args()
    if not args.docs.is_dir():
        raise SystemExit(f"Docs directory not found: {args.docs}")
    asyncio.run(run(args.provider, args.model, args.docs, args.prompt))


if __name__ == "__main__":
    main()
