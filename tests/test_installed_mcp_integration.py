from __future__ import annotations

import json
import hashlib
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from installed_mcp import (  # noqa: E402
    McpState,
    configure_or_repair_mcp,
    ensure_fresh_install_mcp,
    installed_mcp_entry,
)


ANCHOR = "rc5 installed mcp retrieval anchor"


class _EmbeddingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length))
        text = str(payload.get("input", "")).lower()
        vector = [1.0, 0.0, 0.0] if ANCHOR in text else [0.0, 1.0, 0.0]
        body = json.dumps({"data": [{"embedding": vector}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        pass


def _runtime_directory() -> Path:
    explicit = os.environ.get("MEMORY_MATRIX_BUNDLED_RUNTIME")
    candidates = [
        Path(explicit) if explicit else None,
        ROOT / "packaging" / "staging" / "app" / "runtime",
        Path(sys.executable).resolve().parent,
    ]
    for candidate in candidates:
        if candidate is None or not (candidate / "python.exe").is_file():
            continue
        probe = subprocess.run(
            [str(candidate / "python.exe"), "-c", "import faiss,fastmcp,requests"],
            capture_output=True,
            timeout=20,
        )
        if probe.returncode == 0:
            return candidate.resolve()
    raise AssertionError("No complete Memory Matrix runtime is available for MCP integration")


class _McpProcess:
    def __init__(self, entry: dict, environment: dict):
        self.stderr = []
        self.responses = queue.Queue()
        merged_environment = os.environ.copy()
        merged_environment.update(environment)
        merged_environment["PYTHONDONTWRITEBYTECODE"] = "1"
        self.process = subprocess.Popen(
            [entry["command"], *entry["args"]],
            cwd=entry["cwd"],
            env=merged_environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self.stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self.stdout_thread.start()
        self.stderr_thread.start()

    def _read_stdout(self):
        for line in self.process.stdout:
            try:
                self.responses.put(json.loads(line))
            except json.JSONDecodeError:
                self.responses.put({"non_json": line.rstrip()})

    def _read_stderr(self):
        self.stderr.extend(self.process.stderr.readlines())

    def send(self, document):
        self.process.stdin.write(json.dumps(document) + "\n")
        self.process.stdin.flush()

    def request(self, request_id: int, method: str, params: dict):
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            }
        )
        while True:
            response = self.responses.get(timeout=20)
            if response.get("id") == request_id:
                return response

    def initialize(self):
        response = self.request(
            1,
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "memory-matrix-rc5-test", "version": "1"},
            },
        )
        self.send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            }
        )
        return response

    def close(self):
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=10)
        self.stdout_thread.join(timeout=5)
        self.stderr_thread.join(timeout=5)
        for stream in (self.process.stdout, self.process.stderr):
            if stream and not stream.closed:
                stream.close()


class InstalledMcpEndToEndRegressionTest(unittest.TestCase):
    def test_generated_installed_entry_runs_production_search_and_env_is_required(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            temp = Path(temporary_directory)
            profile = temp / "C" / "Users" / "Test User"
            app_dir = profile / "AppData" / "Local" / "Programs" / "Memory Matrix"
            data_dir = profile / "AppData" / "Local" / "Memory Matrix"
            scripts = app_dir / "scripts"
            shutil.copytree(SCRIPTS, scripts)
            shutil.copy2(ROOT / "Memory Matrix Configuration Check.cmd", app_dir)
            runtime_link = app_dir / "runtime"
            created = subprocess.run(
                [
                    os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"),
                    "/d",
                    "/c",
                    "mklink",
                    "/J",
                    str(runtime_link),
                    str(_runtime_directory()),
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
            try:
                self.assertFalse((app_dir / "config.json").exists())
                conversations = profile / ".lmstudio" / "conversations"
                conversations.mkdir(parents=True)
                source = conversations / "rc5.conversation.json"
                source.write_text(
                    json.dumps(
                        {
                            "id": "rc5-installed-mcp",
                            "name": "RC5 installed MCP",
                            "messages": [
                                {
                                    "role": "user",
                                    "createdAt": "2026-01-01T00:00:00Z",
                                    "content": ANCHOR,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

                server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbeddingHandler)
                server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                server_thread.start()
                try:
                    config_path = data_dir / "config.json"
                    config_path.parent.mkdir(parents=True)
                    config_path.write_text(
                        json.dumps(
                            {
                                "conversation_dir": str(conversations),
                                "db_path": str(data_dir / "data" / "memory.db"),
                                "faiss_index_path": str(data_dir / "index" / "memory.faiss"),
                                "faiss_ids_path": str(data_dir / "index" / "chunk_ids.json"),
                                "faiss_manifest_path": str(data_dir / "index" / "memory.manifest.json"),
                                "lmstudio_embeddings_url": f"http://127.0.0.1:{server.server_port}/v1/embeddings",
                                "embedding_model": "rc5-deterministic-local-test",
                                "poll_seconds": 1,
                                "chunk_chars": 1800,
                                "chunk_overlap": 200,
                                "hybrid_semantic_weight": 0.7,
                                "hybrid_keyword_weight": 0.3,
                                "default_top_k": 8,
                            }
                        ),
                        encoding="utf-8",
                    )
                    mcp_path = profile / ".lmstudio" / "mcp.json"
                    fresh = ensure_fresh_install_mcp(
                        mcp_path,
                        app_dir,
                        config_path,
                        expected_user_dir=mcp_path.parent,
                    )
                    self.assertTrue(fresh.changed)
                    self.assertEqual(fresh.state, McpState.CONFIGURED)
                    entry = json.loads(mcp_path.read_text(encoding="utf-8"))[
                        "mcpServers"
                    ]["memory-matrix"]
                    environment = entry["env"]
                    launcher_environment = {
                        **os.environ,
                        "LOCALAPPDATA": str(profile / "AppData" / "Local"),
                        "USERPROFILE": str(profile),
                        "MEMORY_MATRIX_NO_PAUSE": "1",
                        "PYTHONDONTWRITEBYTECODE": "1",
                    }
                    checked = subprocess.run(
                        [
                            launcher_environment.get(
                                "COMSPEC", r"C:\Windows\System32\cmd.exe"
                            ),
                            "/d",
                            "/c",
                            str(app_dir / "Memory Matrix Configuration Check.cmd"),
                        ],
                        cwd=temp,
                        env=launcher_environment,
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(
                        checked.returncode, 0, checked.stdout + checked.stderr
                    )
                    snippet = data_dir / "mcp-memory-matrix.json"
                    self.assertEqual(
                        json.loads(snippet.read_text(encoding="utf-8"))[
                            "mcpServers"
                        ]["memory-matrix"],
                        entry,
                    )
                    self.assertIn("MCP snippet written:", checked.stdout)

                    ingest = subprocess.run(
                        [entry["command"], str(scripts / "ingest.py"), str(conversations)],
                        cwd=entry["cwd"],
                        env={**os.environ, **environment, "PYTHONDONTWRITEBYTECODE": "1"},
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertEqual(ingest.returncode, 0, ingest.stdout + ingest.stderr)
                    self.assertIn("Ingested 1/1 files", ingest.stdout)

                    mcp = _McpProcess(entry, environment)
                    try:
                        initialized = mcp.initialize()
                        self.assertEqual(initialized["result"]["serverInfo"]["name"], "LM Studio Memory Matrix")
                        tools = mcp.request(2, "tools/list", {})
                        self.assertIn(
                            "search_memory",
                            [tool["name"] for tool in tools["result"]["tools"]],
                        )
                        result = mcp.request(
                            3,
                            "tools/call",
                            {"name": "search_memory", "arguments": {"query": ANCHOR}},
                        )
                        self.assertFalse(result["result"].get("isError", False), result)
                        self.assertIn(ANCHOR, json.dumps(result))
                    finally:
                        mcp.close()

                    stale_document = json.loads(mcp_path.read_text(encoding="utf-8"))
                    stale_document["unknownTop"] = {"preserve": True}
                    stale_document["mcpServers"]["unrelated"] = {
                        "command": "unrelated.exe",
                        "unknown": "keep",
                    }
                    stale_document["mcpServers"]["memory-matrix"]["cwd"] = str(temp)
                    mcp_path.write_text(
                        json.dumps(stale_document, indent=2), encoding="utf-8"
                    )
                    stale_bytes = mcp_path.read_bytes()
                    repaired = configure_or_repair_mcp(
                        mcp_path,
                        app_dir,
                        config_path,
                        expected_user_dir=mcp_path.parent,
                        confirm=lambda _message: True,
                    )
                    self.assertTrue(repaired.changed)
                    self.assertEqual(repaired.backup_path.read_bytes(), stale_bytes)
                    repaired_document = json.loads(
                        mcp_path.read_text(encoding="utf-8")
                    )
                    self.assertEqual(
                        repaired_document["mcpServers"]["unrelated"],
                        stale_document["mcpServers"]["unrelated"],
                    )
                    self.assertEqual(
                        repaired_document["unknownTop"], stale_document["unknownTop"]
                    )
                    repaired_entry = repaired_document["mcpServers"]["memory-matrix"]
                    repaired_mcp = _McpProcess(repaired_entry, repaired_entry["env"])
                    try:
                        repaired_mcp.initialize()
                        repaired_result = repaired_mcp.request(
                            30,
                            "tools/call",
                            {"name": "search_memory", "arguments": {"query": ANCHOR}},
                        )
                        self.assertFalse(
                            repaired_result["result"].get("isError", False),
                            repaired_result,
                        )
                        self.assertIn(ANCHOR, json.dumps(repaired_result))
                    finally:
                        repaired_mcp.close()

                    broken = _McpProcess(entry, {})
                    try:
                        broken.initialize()
                        failure = broken.request(
                            3,
                            "tools/call",
                            {"name": "search_memory", "arguments": {"query": ANCHOR}},
                        )
                        self.assertTrue(failure["result"].get("isError"), failure)
                        diagnostic = "\n".join(
                            item.get("text", "")
                            for item in failure["result"].get("content", [])
                        ).replace("\\\\", "\\")
                        self.assertIn(str(app_dir / "config.json"), diagnostic)
                        self.assertNotIn(str(config_path), diagnostic)
                    finally:
                        broken.close()

                    invalid_environment = {
                        "MEMORY_MATRIX_CONFIG_PATH": f'"{config_path}"'
                    }
                    invalid = _McpProcess(entry, invalid_environment)
                    try:
                        invalid.initialize()
                        failure = invalid.request(
                            4,
                            "tools/call",
                            {"name": "search_memory", "arguments": {"query": ANCHOR}},
                        )
                        self.assertTrue(failure["result"].get("isError"), failure)
                        diagnostic = "\n".join(
                            item.get("text", "")
                            for item in failure["result"].get("content", [])
                        )
                        self.assertIn("config", diagnostic.lower())
                        self.assertRegex(
                            diagnostic.lower(), r"not found|invalid argument"
                        )
                    finally:
                        invalid.close()
                    self.assertEqual(
                        hashlib.sha256(source.read_bytes()).hexdigest(), source_hash
                    )
                finally:
                    server.shutdown()
                    server.server_close()
                    server_thread.join(timeout=5)
            finally:
                if runtime_link.exists():
                    runtime_link.rmdir()


if __name__ == "__main__":
    unittest.main()
