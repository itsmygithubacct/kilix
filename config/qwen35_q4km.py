"""Qwen3.5-4B Q4_K_M offer for the model wizard, OMP, and the Pi VM profile.

The weights stay out of this tree. `kilix models install qwen3.5-4b-q4km`
shows Apache-2.0 and downloads the pinned GGUF. Consumers start llama.cpp
at context 32,768 and report the n_ctx the server actually prints.
"""
from __future__ import annotations

import re

ID = "qwen3.5-4b-q4km"
OMP_ID = "qwen3.5-4b-q4_k_m"
FILE_NAME = "Qwen3.5-4B-Q4_K_M.gguf"
SIZE = 2_740_937_888
SHA256 = "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4"
CONTEXT = 32768
REVISION = "e87f176479d0855a907a41277aca2f8ee7a09523"
LICENCE = "Apache-2.0"
NOTICE_BYTES = 11358
INSTALL = "kilix models install qwen3.5-4b-q4km"
OMP_PORT = 18084
_N_CTX = re.compile(r"n_ctx(?:_train)?\s*[=:]\s*(\d+)")


def llama_cpp_argv(path: str, *, server: str = "llama-server") -> list[str]:
    return [server, "--model", path, "--ctx-size", str(CONTEXT), "--jinja"]


def omp_argv(path: str, *, server: str = "llama-server") -> list[str]:
    return [
        server, "--model", path, "--alias", OMP_ID, "--host", "127.0.0.1",
        "--port", str(OMP_PORT), "--ctx-size", str(CONTEXT), "--jinja",
    ]


def pi_profile() -> dict:
    return {
        "model_id": ID,
        "file": FILE_NAME,
        "sha256": SHA256,
        "context": CONTEXT,
        "name": "Qwen3.5 4B Q4_K_M",
        "install": INSTALL,
    }


def reported_context(log: str) -> int:
    """The last n_ctx the server log actually printed."""
    found = _N_CTX.findall(log)
    if not found:
        raise ValueError("llama.cpp did not report n_ctx")
    return int(found[-1])


def require_context(log: str, expected: int = CONTEXT) -> int:
    got = reported_context(log)
    if got != expected:
        raise ValueError(f"server reported n_ctx {got}, requested {expected}")
    return got


def offer_row() -> dict:
    installed = SIZE + NOTICE_BYTES
    return {
        "id": ID,
        "label": "Qwen3.5 4B Q4_K_M",
        "provider": "kilix-llm",
        "download_bytes": SIZE,
        "installed_bytes": installed,
        "temporary_bytes": installed,
        "manifest_digest": "",
        "context": CONTEXT,
        "runtime": "llama.cpp",
        "sha256": SHA256,
        "install": INSTALL,
    }


def catalog_rows(existing):
    """Keep a content-catalog row, and offer the file when that row is absent."""
    rows = []
    found = False
    for row in existing:
        item = dict(row)
        if item.get("id") == ID:
            found = True
            item.setdefault("context", CONTEXT)
            item.setdefault("runtime", "llama.cpp")
            item.setdefault("sha256", SHA256)
            item.setdefault("install", INSTALL)
        rows.append(item)
    if not found:
        rows.append(offer_row())
    return rows
