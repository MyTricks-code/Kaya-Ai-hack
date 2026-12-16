from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

import chromadb
from chromadb.utils import embedding_functions

BASE_DIR = Path(__file__).resolve().parent.parent
STORE_DIR = BASE_DIR / ".kg_store"
CHROMA_DIR = STORE_DIR / "chroma"
GRAPH_PATH = STORE_DIR / "policy_graph.json"

VALID_CATEGORIES = {"policy", "guardrails", "trade_offs", "security"}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _split_clauses(content: str, max_chars: int = 600) -> list[str]:
    parts = [p.strip() for p in re.split(r"\n\s*\n|\n[-*]\s+", content) if p.strip()]
    chunks: list[str] = []
    buf = ""
    for part in parts:
        if len(buf) + len(part) + 2 <= max_chars:
            buf = f"{buf}\n\n{part}" if buf else part
        else:
            if buf:
                chunks.append(buf)
            buf = part[:max_chars]
    if buf:
        chunks.append(buf)
    return chunks or [content[:max_chars]]


def _infer_category(text: str, explicit_category: str = "") -> str:
    cat = explicit_category.strip().lower().replace("-", "_").replace(" ", "_")
    if cat in VALID_CATEGORIES:
        return cat
    low = text.lower()
    if any(k in low for k in ("secret", "auth", "token", "password", "injection", "xss", "csrf", "privilege", "sqli", "cve", "encrypt", "sanitize", "security")):
        return "security"
    if any(k in low for k in ("trade-off", "tradeoff", "sacrific", "vs.", "latency vs", "cost vs", "speed vs", "deliberate")):
        return "trade_offs"
    if any(k in low for k in ("must not", "never", "forbid", "guardrail", "limit", "cap", "block", "human confirmation", "require_confirmation")):
        return "guardrails"
    return "policy"


def _get_collection():
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)

    if not os.getenv("GEMINI_API_KEY") and os.getenv("GOOGLE_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]

    ef = embedding_functions.GoogleGeminiEmbeddingFunction(
        model_name="gemini-embedding-001",
        task_type="RETRIEVAL_DOCUMENT",
        api_key_env_var="GEMINI_API_KEY",
    )
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    return client.get_or_create_collection(name="agent_a_policy_kg", embedding_function=ef)


def _load_graph() -> dict[str, Any]:
    if GRAPH_PATH.exists():
        try:
            return json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {
        "nodes": {},  # node_id -> {id, label, category, scope, hash}
        "edges": [],  # list of {from, to, relation}
    }


def _save_graph(graph: dict[str, Any]) -> None:
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    GRAPH_PATH.write_text(json.dumps(graph, indent=2), encoding="utf-8")


def ingest_resource_to_kg(
    source_name: str,
    content: str,
    category: str = "",
    scope: str = "global",
    related_to: list[str] | None = None,
) -> dict[str, Any]:
    """
    Ingests direct user content/resource into the local knowledge graph + Chroma vector store.
    Skips re-embedding if content hash matches what is already indexed.
    """
    content = content.strip()
    if not content:
        return {"status": "skipped", "reason": "Empty content provided."}

    resolved_cat = _infer_category(content, category)
    doc_hash = _hash(f"{resolved_cat}|{scope}|{content}")
    node_id = f"{resolved_cat}:{source_name.strip()}"

    graph = _load_graph()
    existing_node = graph["nodes"].get(node_id)
    if existing_node and existing_node.get("hash") == doc_hash:
        return {
            "status": "unchanged_skipped",
            "node_id": node_id,
            "category": resolved_cat,
            "scope": scope,
            "total_nodes": len(graph["nodes"]),
        }

    collection = _get_collection()
    try:
        collection.delete(where={"node_id": node_id})
    except Exception:
        pass

    clauses = _split_clauses(content)
    ids = [f"{node_id}::{i}::{doc_hash[:8]}" for i, _ in enumerate(clauses)]
    metadatas = [
        {
            "node_id": node_id,
            "source_name": source_name.strip(),
            "category": resolved_cat,
            "scope": scope.strip() or "global",
            "clause_idx": i,
            "hash": doc_hash,
        }
        for i, _ in enumerate(clauses)
    ]
    collection.add(ids=ids, documents=clauses, metadatas=metadatas)

    graph["nodes"][node_id] = {
        "id": node_id,
        "source_name": source_name.strip(),
        "category": resolved_cat,
        "scope": scope.strip() or "global",
        "hash": doc_hash,
        "clause_count": len(clauses),
    }

    # Link related nodes (e.g., a security rule constraining a trade-off or policy)
    for target in (related_to or []):
        target_clean = target.strip()
        if target_clean:
            edge = {"from": node_id, "to": target_clean, "relation": "constrains_or_relates"}
            if edge not in graph["edges"]:
                graph["edges"].append(edge)

    _save_graph(graph)
    return {
        "status": "indexed",
        "node_id": node_id,
        "category": resolved_cat,
        "scope": scope,
        "clauses_indexed": len(clauses),
        "total_nodes": len(graph["nodes"]),
        "total_edges": len(graph["edges"]),
    }


def query_kg_for_verification(proposed_change: str, target_scope: str = "", top_k: int = 6) -> dict[str, Any]:
    """
    Retrieves graph nodes, edges, and top matching policy/guardrail/trade-off/security clauses
    relevant to a proposed code change.
    """
    graph = _load_graph()
    nodes_by_cat: dict[str, list[dict[str, Any]]] = {c: [] for c in sorted(VALID_CATEGORIES)}
    for n in graph["nodes"].values():
        c = n.get("category", "policy")
        nodes_by_cat.setdefault(c, []).append(n)

    matches: list[dict[str, Any]] = []
    collection = _get_collection()
    if collection.count() > 0:
        q = f"{target_scope} {proposed_change}".strip()[:400]
        where_filter = {"scope": target_scope.strip()} if target_scope.strip() else None
        try:
            res = collection.query(
                query_texts=[q],
                n_results=min(top_k, collection.count()),
                where=where_filter,
            )
        except Exception:
            res = collection.query(query_texts=[q], n_results=min(top_k, collection.count()))

        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        for doc, meta in zip(docs, metas):
            m = meta or {}
            matches.append({
                "node_id": m.get("node_id", ""),
                "category": m.get("category", ""),
                "scope": m.get("scope", ""),
                "clause": doc[:500],
            })

    return {
        "graph_summary": {
            "total_nodes": len(graph["nodes"]),
            "total_edges": len(graph["edges"]),
            "nodes_by_category": {k: [x["id"] for x in v] for k, v in nodes_by_cat.items()},
        },
        "graph_edges": graph["edges"][-30:],
        "matched_clauses": matches,
    }