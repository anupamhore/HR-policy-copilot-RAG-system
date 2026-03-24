"""
Vector store service using ChromaDB + OpenAI embeddings.

API compatibility notes:
- chromadb 1.x: PersistentClient(path=...) only, Settings class removed
- langchain-chroma 1.x: Chroma class moved to langchain_chroma, persist() removed
  (persistence is automatic), collection_metadata still supported
- langchain 1.x: RecursiveCharacterTextSplitter moved to langchain_text_splitters
- langchain-openai 1.x: OpenAIEmbeddings constructor unchanged
"""
from __future__ import annotations

import logging
from typing import Optional

import chromadb
from core.config import get_settings
from core.constants import (CHROMA_COLLECTION_NAME, CHUNK_OVERLAP, CHUNK_SIZE,
                            OPENAI_EMBEDDING_MODEL, TOP_K_RETRIEVAL)
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from services.pdf_parser import ParsedDocument

logger = logging.getLogger(__name__)


def _get_embeddings() -> OpenAIEmbeddings:
    settings = get_settings()
    return OpenAIEmbeddings(
        model=OPENAI_EMBEDDING_MODEL,
        api_key=settings.openai_api_key,   # langchain-openai 1.x uses api_key not openai_api_key
    )


def _get_chroma_client() -> chromadb.PersistentClient:
    """chromadb 1.x: only accepts path= argument."""
    settings = get_settings()
    return chromadb.PersistentClient(path=settings.chroma_persist_dir)


def _get_vectorstore() -> Chroma:
    settings = get_settings()
    # Use client-based initialization to properly connect to persistent collection
    client = _get_chroma_client()
    return Chroma(
        collection_name=CHROMA_COLLECTION_NAME,
        client=client,
        embedding_function=_get_embeddings(),
        collection_metadata={"hnsw:space": "cosine"},
    )


# ─── Chunking ────────────────────────────────────────────────────────────────

def _build_chunks(
    parsed: ParsedDocument,
    base_name: str,
    version: int,
    doc_id: str,
) -> list[Document]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    chunks: list[Document] = []

    for page in parsed.pages:
        page_text = page.full_text()
        if not page_text.strip():
            continue

        splits = splitter.split_text(page_text)
        for idx, chunk_text in enumerate(splits):
            has_table = "---" in chunk_text and "|" in chunk_text
            chunks.append(
                Document(
                    page_content=chunk_text,
                    metadata={
                        "doc_id": doc_id,
                        "base_name": base_name,
                        "version": version,
                        "filename": parsed.filename,
                        "page_number": page.page_number,
                        "chunk_index": idx,
                        "has_table": has_table,
                        "page_count": parsed.page_count,
                        "policy_name": base_name.replace("_", " ").title(),
                        "source": f"{parsed.filename}#page{page.page_number}",
                    },
                )
            )

    return chunks


# ─── Public API ──────────────────────────────────────────────────────────────

def ingest_document(
    parsed: ParsedDocument,
    base_name: str,
    version: int,
    doc_id: str,
) -> int:
    chunks = _build_chunks(parsed, base_name, version, doc_id)
    if not chunks:
        logger.warning("No chunks generated for %s v%s", base_name, version)
        return 0

    vectorstore = _get_vectorstore()
    ids = [
        f"{base_name}_v{version}_p{c.metadata['page_number']}_c{c.metadata['chunk_index']}"
        for c in chunks
    ]

    vectorstore.add_documents(documents=chunks, ids=ids)
    logger.info("Ingested %d chunks for %s v%s", len(chunks), base_name, version)
    return len(chunks)


def get_all_policy_names() -> list[str]:
    try:
        client = _get_chroma_client()
        collection = client.get_or_create_collection(CHROMA_COLLECTION_NAME)
        results = collection.get(include=["metadatas"], limit=10000)
        names = list({m.get("base_name") for m in results["metadatas"] if m.get("base_name")})
        return sorted(names)
    except Exception:
        return []


def _normalize_policy_name(base_name: Optional[str]) -> Optional[str]:
    """
    Normalize policy name from classifier output to match database format.
    
    Classifier outputs: "leave_policy", "travel_policy", "office_time", etc.
    Database has: "leavepolicy", "travel", "officetime", "noticeperiod", "separation"
    
    Strategy: Try multiple normalization approaches to find a database match.
    """
    if not base_name:
        return None
    
    # Get all valid policy names in database
    valid_names = get_all_policy_names()
    
    # Try multiple normalization strategies in order
    strategies = [
        base_name.lower(),                           # 1. Just lowercase
        base_name.replace("_", "").lower(),          # 2. Remove underscores
        (base_name.replace("_policy", "")            # 3. Remove "_policy" suffix
         .replace("_", "").lower()),
        (base_name.replace("_", "")                  # 4. Remove underscores, then "policy"
         .replace("policy", "").lower()),
    ]
    
    # Return first strategy that matches a valid policy
    for strategy_result in strategies:
        if strategy_result in valid_names:
            return strategy_result
    
    # If no match, return the best guess (underscores removed)
    return base_name.replace("_", "").lower()


def get_retriever(
    base_name: Optional[str] = None,
    version: Optional[int] = None,
    top_k: int = TOP_K_RETRIEVAL,
):
    vectorstore = _get_vectorstore()

    # Normalize base_name using smart strategy matching
    base_name = _normalize_policy_name(base_name)

    where_filter: Optional[dict] = None
    if base_name and version:
        # If both specified, use them
        where_filter = {"$and": [{"base_name": base_name}, {"version": version}]}
    elif base_name:
        # If only base_name specified, search that policy across all versions
        # (ChromaDB will naturally prioritize semantic similarity, including latest)
        where_filter = {"base_name": base_name}
    # If neither specified, search all policies (no filter)

    retriever = vectorstore.as_retriever(
        search_type="mmr",
        search_kwargs={
            "k": top_k,
            "fetch_k": top_k * 3,
            "filter": where_filter,
        },
    )
    return retriever


def get_latest_version_in_store(base_name: str) -> Optional[int]:
    try:
        # Normalize base_name using smart strategy matching
        base_name = _normalize_policy_name(base_name)
        
        if not base_name:
            return None
        
        client = _get_chroma_client()
        collection = client.get_or_create_collection(CHROMA_COLLECTION_NAME)
        results = collection.get(
            where={"base_name": base_name},
            include=["metadatas"],
            limit=1000,
        )
        if not results["metadatas"]:
            return None
        versions = [m["version"] for m in results["metadatas"] if "version" in m]
        return max(versions) if versions else None
    except Exception as exc:
        logger.error("Error querying ChromaDB for latest version: %s", exc)
        return None


def fetch_chunks_for_version(base_name: str, version: int) -> list[str]:
    try:
        # Normalize base_name using smart strategy matching
        base_name = _normalize_policy_name(base_name)
        
        if not base_name:
            return []
        
        client = _get_chroma_client()
        collection = client.get_or_create_collection(CHROMA_COLLECTION_NAME)
        results = collection.get(
            where={"$and": [{"base_name": base_name}, {"version": version}]},
            include=["documents"],
            limit=5000,
        )
        return results["documents"] or []
    except Exception:
        return []
