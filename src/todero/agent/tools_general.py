"""General-purpose tool handlers: web, file I/O, exec.

Handler implementations for tools that give the agent internet access,
workspace file management, and shell command execution.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import httpx
import structlog

from todero import config

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Workspace sandbox helper
# ---------------------------------------------------------------------------

def _resolve_workspace_path(workspace: Path, user_path: str) -> Path:
    """Resolve a user-provided path relative to the workspace directory.

    Raises ValueError if the resolved path escapes the workspace boundary
    or if the path is absolute.
    """
    if not user_path:
        raise ValueError("Path cannot be empty")

    candidate = Path(user_path)

    # Reject absolute paths — everything must be relative to workspace
    if candidate.is_absolute():
        raise ValueError("Absolute paths are not allowed. Use a path relative to the workspace.")

    resolved = (workspace / candidate).resolve()
    workspace_resolved = workspace.resolve()

    # Ensure the resolved path is within the workspace
    try:
        resolved.relative_to(workspace_resolved)
    except ValueError:
        raise ValueError("Path outside workspace boundary")

    # Reject symlinks that escape the workspace
    if resolved.is_symlink():
        target = resolved.resolve()
        try:
            target.relative_to(workspace_resolved)
        except ValueError:
            raise ValueError("Symlink target is outside workspace boundary")

    return resolved


# ---------------------------------------------------------------------------
# Web tools
# ---------------------------------------------------------------------------

async def web_search(params: dict) -> dict:
    """Search the web via Tavily API."""
    api_key = config.TAVILY_API_KEY
    if not api_key:
        return {"status": "error", "message": "No TAVILY_API_KEY configured. Set the environment variable."}

    query = params.get("query", "").strip()
    if not query:
        return {"status": "error", "message": "query is required"}

    max_results = min(int(params.get("max_results", config.WEB_SEARCH_MAX_RESULTS)), 10)

    try:
        async with httpx.AsyncClient(timeout=config.WEB_FETCH_TIMEOUT) as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": api_key,
                    "query": query,
                    "max_results": max_results,
                    "include_answer": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
    except httpx.TimeoutException:
        return {"status": "error", "message": "Web search timed out. Try again later."}
    except httpx.HTTPStatusError as e:
        return {"status": "error", "message": f"Web search failed: HTTP {e.response.status_code}"}
    except Exception as e:
        return {"status": "error", "message": f"Web search failed: {e}"}

    results = [
        {
            "title": r.get("title", ""),
            "url": r.get("url", ""),
            "snippet": r.get("content", "")[:500],
        }
        for r in data.get("results", [])
    ]
    return {"status": "ok", "data": results}


async def web_fetch(params: dict) -> dict:
    """Fetch and extract readable text from a URL."""
    url = params.get("url", "").strip()
    if not url:
        return {"status": "error", "message": "url is required"}

    max_chars = int(params.get("max_chars", config.WEB_FETCH_MAX_CHARS))
    max_response_bytes = 2 * 1024 * 1024  # 2MB

    try:
        async with httpx.AsyncClient(
            timeout=config.WEB_FETCH_TIMEOUT,
            follow_redirects=True,
            max_redirects=5,
        ) as client:
            resp = await client.get(url)
            resp.raise_for_status()
    except httpx.TimeoutException:
        return {"status": "error", "message": f"Failed to fetch URL: connection timeout ({config.WEB_FETCH_TIMEOUT}s)"}
    except httpx.HTTPStatusError as e:
        return {"status": "error", "message": f"Failed to fetch URL: HTTP {e.response.status_code}"}
    except Exception as e:
        return {"status": "error", "message": f"Failed to fetch URL: {e}"}

    content_type = resp.headers.get("content-type", "")
    if not any(t in content_type for t in ("text/", "application/xhtml", "application/xml")):
        return {"status": "error", "message": f"Unsupported content type: {content_type}. Only text/HTML pages are supported."}

    raw = resp.text
    if len(raw.encode("utf-8", errors="replace")) > max_response_bytes:
        raw = raw[:max_response_bytes // 2]  # rough truncation

    # Extract readable content
    content = _extract_content(raw)
    truncated = False
    if len(content) > max_chars:
        content = content[:max_chars]
        truncated = True

    if not content.strip():
        return {"status": "ok", "data": "(Page returned no extractable text content)"}

    result: dict = {"status": "ok", "data": content}
    if truncated:
        result["truncated"] = True
    return result


def _extract_content(html: str) -> str:
    """Extract readable text from HTML using readability, with fallback."""
    try:
        from readability import Document
        doc = Document(html)
        summary = doc.summary()
        title = doc.title()
        # Strip remaining HTML tags from the summary
        text = _strip_html_tags(summary)
        if title and text:
            return f"# {title}\n\n{text}"
        return text or title or ""
    except Exception:
        logger.debug("readability_fallback", reason="readability extraction failed")
        return _strip_html_tags(html)


def _strip_html_tags(html: str) -> str:
    """Basic HTML tag stripping fallback."""
    # Remove script and style blocks
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", html, flags=re.DOTALL | re.IGNORECASE)
    # Remove all HTML tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    # Decode common entities
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    text = text.replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    return text


# ---------------------------------------------------------------------------
# File I/O tools
# ---------------------------------------------------------------------------

async def file_read(params: dict, workspace: Path) -> dict:
    """Read a text file from the workspace."""
    try:
        path = _resolve_workspace_path(workspace, params.get("path", ""))
    except ValueError as e:
        return {"status": "error", "message": str(e)}

    if not path.is_file():
        return {"status": "error", "message": f"File not found: {params.get('path', '')}"}

    try:
        content = path.read_text(encoding="utf-8")
    except PermissionError:
        return {"status": "error", "message": f"Permission denied: {params.get('path', '')}"}
    except UnicodeDecodeError:
        return {"status": "error", "message": f"Cannot read binary file: {params.get('path', '')}"}
    except Exception as e:
        return {"status": "error", "message": f"Read error: {e}"}

    max_lines = params.get("max_lines")
    if max_lines is not None:
        lines = content.splitlines(keepends=True)
        max_lines = int(max_lines)
        if len(lines) > max_lines:
            content = "".join(lines[:max_lines])
            content += f"\n... ({len(lines) - max_lines} more lines)"

    return {"status": "ok", "data": content}


async def file_write(params: dict, workspace: Path) -> dict:
    """Create or overwrite a text file in the workspace."""
    try:
        path = _resolve_workspace_path(workspace, params.get("path", ""))
    except ValueError as e:
        return {"status": "error", "message": str(e)}

    content = params.get("content", "")

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except PermissionError:
        return {"status": "error", "message": f"Permission denied: {params.get('path', '')}"}
    except Exception as e:
        return {"status": "error", "message": f"Write error: {e}"}

    byte_count = len(content.encode("utf-8"))
    return {"status": "ok", "data": f"Written {byte_count} bytes to {params.get('path', '')}"}


async def file_edit(params: dict, workspace: Path) -> dict:
    """Edit a file by replacing a specific string."""
    try:
        path = _resolve_workspace_path(workspace, params.get("path", ""))
    except ValueError as e:
        return {"status": "error", "message": str(e)}

    if not path.is_file():
        return {"status": "error", "message": f"File not found: {params.get('path', '')}"}

    old_string = params.get("old_string", "")
    new_string = params.get("new_string", "")

    if not old_string:
        return {"status": "error", "message": "old_string cannot be empty"}

    try:
        content = path.read_text(encoding="utf-8")
    except Exception as e:
        return {"status": "error", "message": f"Read error: {e}"}

    count = content.count(old_string)
    if count == 0:
        return {"status": "error", "message": "String not found in file"}
    if count > 1:
        return {
            "status": "error",
            "message": f"Multiple matches found ({count}). Provide more context to make the match unique.",
        }

    new_content = content.replace(old_string, new_string, 1)
    try:
        path.write_text(new_content, encoding="utf-8")
    except Exception as e:
        return {"status": "error", "message": f"Write error: {e}"}

    return {"status": "ok", "data": f"Replaced 1 occurrence in {params.get('path', '')}"}


# ---------------------------------------------------------------------------
# Exec tool
# ---------------------------------------------------------------------------

async def exec_command(params: dict, workspace: Path) -> dict:
    """Execute a shell command in the workspace directory."""
    command = params.get("command", "").strip()
    if not command:
        return {"status": "error", "message": "command is required"}

    timeout = min(int(params.get("timeout", config.EXEC_TIMEOUT)), 300)

    try:
        proc = await asyncio.create_subprocess_shell(
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(workspace),
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {
                "status": "error",
                "message": f"Command timed out after {timeout} seconds",
            }

        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        exit_code = proc.returncode or 0

        return {
            "status": "ok",
            "data": {
                "stdout": stdout,
                "stderr": stderr,
                "exit_code": exit_code,
                "timed_out": False,
            },
        }

    except Exception as e:
        return {"status": "error", "message": f"Execution failed: {e}"}
