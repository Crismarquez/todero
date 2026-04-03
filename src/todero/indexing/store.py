"""Vespa vector store wrapper.

Handles schema deployment, document upsert, and hybrid search (dense ANN + BM25).
Schema is deployed on first run via Vespa's config API (port 19071).
"""

from __future__ import annotations

import io
import json
import zipfile
from urllib.parse import urlparse

import httpx
import structlog

logger = structlog.get_logger()

_SCHEMA_NAME = "todero_content"

_SERVICES_XML = """\
<?xml version="1.0" encoding="utf-8" ?>
<services version="1.0">
  <container id="default" version="1.0">
    <search />
    <document-api />
  </container>
  <content id="content" version="1.0">
    <min-redundancy>1</min-redundancy>
    <documents>
      <document type="todero_content" mode="index" />
    </documents>
    <nodes>
      <node hostalias="node1" distribution-key="0" />
    </nodes>
  </content>
</services>
"""

_SCHEMA_SD = """\
schema todero_content {
    document todero_content {
        field doc_id type string {
            indexing: summary | attribute
        }
        field title type string {
            indexing: summary | index
            index: enable-bm25
        }
        field content type string {
            indexing: summary | index
            index: enable-bm25
        }
        field source_type type string {
            indexing: summary | attribute
        }
        field service_account_id type string {
            indexing: summary | attribute
        }
        field url type string {
            indexing: summary | attribute
        }
        field chunk_index type int {
            indexing: summary | attribute
        }
        field metadata type string {
            indexing: summary | attribute
        }
        field dense_embedding type tensor<float>(x[3072]) {
            indexing: attribute | index
            attribute {
                distance-metric: angular
            }
            index {
                hnsw {
                    max-links-per-node: 16
                    neighbors-to-explore-at-insert: 500
                }
            }
        }
    }

    fieldset default {
        fields: title, content
    }

    rank-profile hybrid inherits default {
        inputs {
            query(dense) tensor<float>(x[3072])
        }
        first-phase {
            expression: 0.7 * cos(distance(field, dense_embedding)) + 0.3 * (bm25(title) + bm25(content))
        }
    }

    rank-profile bm25 inherits default {
        first-phase {
            expression: bm25(title) + bm25(content)
        }
    }
}
"""


class VespaStore:
    """Vespa document store with hybrid search (dense ANN + BM25)."""

    def __init__(self, vespa_url: str) -> None:
        self._url = vespa_url.rstrip("/")
        parsed = urlparse(vespa_url)
        self._config_url = f"{parsed.scheme}://{parsed.hostname}:19071"
        self._client = httpx.AsyncClient(timeout=30.0)
        self.available = False

    async def ensure_schema(self) -> bool:
        """Deploy Vespa schema if Vespa is reachable. Returns True on success."""
        try:
            resp = await self._client.get(
                f"{self._config_url}/state/v1/health", timeout=5.0
            )
            if resp.status_code != 200:
                logger.warning("vespa_not_healthy", status=resp.status_code)
                return False
        except Exception as e:
            logger.warning("vespa_unreachable", error=str(e))
            return False

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("services.xml", _SERVICES_XML)
            zf.writestr(f"schemas/{_SCHEMA_NAME}.sd", _SCHEMA_SD)

        try:
            resp = await self._client.post(
                f"{self._config_url}/application/v2/tenant/default/prepareandactivate",
                content=buf.getvalue(),
                headers={"Content-Type": "application/zip"},
                timeout=60.0,
            )
            self.available = True
            logger.info("vespa_schema_deployed", status=resp.status_code)
            return True
        except Exception as e:
            logger.error("vespa_deploy_failed", error=str(e))
            return False

    async def upsert(
        self,
        doc_id: str,
        title: str,
        content: str,
        source_type: str,
        service_account_id: str,
        url: str,
        chunk_index: int,
        metadata: dict,
        dense_embedding: list[float],
    ) -> bool:
        """Upsert a document chunk. Returns True on success."""
        if not self.available:
            return False
        safe_id = doc_id.replace("/", "_").replace(" ", "_").replace(":", "_")
        put_url = f"{self._url}/document/v1/todero/{_SCHEMA_NAME}/docid/{safe_id}"
        fields = {
            "doc_id": doc_id,
            "title": title,
            "content": content,
            "source_type": source_type,
            "service_account_id": service_account_id,
            "url": url,
            "chunk_index": chunk_index,
            "metadata": json.dumps(metadata),
            "dense_embedding": {"values": dense_embedding},
        }
        try:
            resp = await self._client.put(put_url, json={"fields": fields})
            return resp.status_code in (200, 201)
        except Exception as e:
            logger.error("vespa_upsert_failed", doc_id=doc_id, error=str(e))
            return False

    async def search(
        self,
        query: str,
        dense_embedding: list[float],
        source_type: str | None = None,
        service_account_id: str | None = None,
        limit: int = 10,
    ) -> list[dict]:
        """Hybrid search combining dense ANN + BM25. Returns hit list."""
        if not self.available:
            return []

        filters: list[str] = []
        if source_type:
            filters.append(f'source_type contains "{source_type}"')
        if service_account_id:
            filters.append(f'service_account_id contains "{service_account_id}"')
        filter_clause = (" and " + " and ".join(filters)) if filters else ""

        yql = (
            f"select doc_id, title, content, source_type, url, chunk_index, metadata "
            f"from {_SCHEMA_NAME} where "
            f"({{targetHits: {limit}}}nearestNeighbor(dense_embedding, query_dense)) or "
            f"({{grammar: 'weakAnd'}}userQuery()){filter_clause}"
        )
        body = {
            "yql": yql,
            "query": query,
            "input.query(query_dense)": dense_embedding,
            "ranking": "hybrid",
            "hits": limit,
        }
        try:
            resp = await self._client.post(f"{self._url}/search/", json=body)
            if resp.status_code != 200:
                logger.warning("vespa_search_failed", status=resp.status_code)
                return []
            data = resp.json()
            results = []
            for hit in data.get("root", {}).get("children", []):
                f = hit.get("fields", {})
                results.append({
                    "doc_id": f.get("doc_id", ""),
                    "title": f.get("title", ""),
                    "content": f.get("content", ""),
                    "source_type": f.get("source_type", ""),
                    "url": f.get("url", ""),
                    "score": hit.get("relevance", 0.0),
                })
            return results
        except Exception as e:
            logger.error("vespa_search_error", error=str(e))
            return []

    async def close(self) -> None:
        await self._client.aclose()
