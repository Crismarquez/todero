"""Indexing pipeline: extract → chunk → embed → store.

Orchestrates service.read_items() → RecursiveChunker →
OpenAI dense embeddings → Vespa upsert → sync_cursor update.
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from chonkie import RecursiveChunker
from openai import AsyncOpenAI

from todero import config
from todero.db.store import Store
from todero.indexing.store import VespaStore
from todero.vault.credentials import Vault

logger = structlog.get_logger()

_CHUNK_SIZE = 512


def _create_service(service_type: str) -> Any:
    from todero.services.email import EmailService
    from todero.services.github import GitHubService
    from todero.services.notion import NotionService

    if service_type == "email":
        return EmailService()
    if service_type == "github":
        return GitHubService()
    if service_type == "notion":
        return NotionService()
    return None


class IndexingPipeline:
    """Extract → chunk → embed → store pipeline per service account."""

    def __init__(self, store: Store, vault: Vault, vespa: VespaStore) -> None:
        self._store = store
        self._vault = vault
        self._vespa = vespa
        self._openai = AsyncOpenAI(api_key=config.OPENAI_API_KEY)
        self._chunker = RecursiveChunker(chunk_size=_CHUNK_SIZE)
        self._automation: Any = None  # set via set_automation_engine

    def set_automation_engine(self, engine: Any) -> None:
        self._automation = engine

    async def sync_service(self, service_account_id: str, full_sync: bool = False) -> int:
        """Sync one service account. Returns number of chunks indexed."""
        sa = await self._store.get_service_account(service_account_id)
        if not sa or sa["status"] != "active":
            return 0

        creds = self._vault.decrypt(sa["encrypted_credentials"], sa["salt"])
        svc = _create_service(sa["service_type"])
        if not svc:
            return 0

        if not await svc.connect(creds):
            await self._store.update_service_account_status(service_account_id, "auth_failed")
            logger.warning("sync_auth_failed", service=sa["service_type"])
            return 0

        cursor = None
        if not full_sync and sa.get("sync_cursor"):
            try:
                cursor = json.loads(sa["sync_cursor"])
            except Exception:
                cursor = None

        chunks_indexed = 0
        new_cursor: dict = {}
        new_items: list[dict] = []

        try:
            async for item in svc.read_items(cursor=cursor):
                new_items.append(item)
                chunks_indexed += await self._process_item(item, sa)
                if item.get("id"):
                    new_cursor["last_id"] = item["id"]
                date_field = item.get("date") or item.get("created_at") or item.get("created_time")
                if date_field:
                    new_cursor["since"] = date_field
        except Exception as e:
            logger.error("sync_error", service=sa["service_type"], error=str(e))
        finally:
            await svc.disconnect()

        if new_cursor:
            await self._store.update_sync_cursor(service_account_id, new_cursor)

        # Evaluate automation rules against new items (T040)
        if self._automation and new_items:
            try:
                triggered = await self._automation.evaluate(service_account_id, new_items)
                if triggered:
                    logger.info("automation_triggered", count=triggered, service=sa["service_type"])
            except Exception as e:
                logger.error("automation_eval_failed", error=str(e))

        logger.info("sync_complete", service=sa["service_type"], chunks=chunks_indexed, id=service_account_id)
        return chunks_indexed

    async def _process_item(self, item: dict, sa: dict) -> int:
        """Chunk, embed, and store one content item. Returns chunks stored."""
        title = item.get("title") or item.get("subject") or ""
        body = item.get("body") or item.get("content") or ""
        text = f"{title}\n\n{body}".strip() if body else title
        if not text:
            return 0

        try:
            chunks = self._chunker.chunk(text)
        except Exception:
            # Fallback: single chunk
            chunks = [type("_C", (), {"text": text})()]

        chunk_texts = [c.text for c in chunks if getattr(c, "text", "").strip()]
        if not chunk_texts:
            return 0

        try:
            embeddings = await self._embed(chunk_texts)
        except Exception as e:
            logger.error("embed_failed", error=str(e))
            return 0

        base_id = f"{sa['service_type']}__{sa['id']}__{item.get('id', '')}"
        stored = 0
        for idx, (chunk, embedding) in enumerate(zip(chunks, embeddings)):
            ok = await self._vespa.upsert(
                doc_id=f"{base_id}__{idx}",
                title=title,
                content=chunk.text if hasattr(chunk, "text") else str(chunk),
                source_type=item.get("source", sa["service_type"]),
                service_account_id=sa["id"],
                url=item.get("url", ""),
                chunk_index=idx,
                metadata={
                    "from": item.get("from", ""),
                    "date": item.get("date") or item.get("created_at") or "",
                    "item_id": item.get("id", ""),
                },
                dense_embedding=embedding,
            )
            if ok:
                stored += 1
        return stored

    async def _embed(self, texts: list[str]) -> list[list[float]]:
        """Get OpenAI dense embeddings for a batch of texts."""
        resp = await self._openai.embeddings.create(
            model=config.EMBEDDING_MODEL,
            input=texts,
            dimensions=config.EMBEDDING_DIMENSIONS,
        )
        return [e.embedding for e in sorted(resp.data, key=lambda x: x.index)]

    async def sync_all(self, full_sync: bool = False) -> dict[str, int]:
        """Sync all active service accounts. Returns {sa_id: chunks_indexed}."""
        accounts = await self._store.get_service_accounts(status="active")
        results: dict[str, int] = {}
        for sa in accounts:
            results[sa["id"]] = await self.sync_service(sa["id"], full_sync=full_sync)
        return results
