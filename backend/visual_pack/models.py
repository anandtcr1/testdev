"""Model weights copied into the pack, so the server never downloads anything."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.services.visual.pack import EMBEDDING_MODEL

LOG = logging.getLogger(__name__)

#: pack folder name -> (Hugging Face repo, files needed)
MODELS: dict[str, tuple[str, list[str]]] = {
    "dinov2-large": (EMBEDDING_MODEL, ["config.json", "preprocessor_config.json", "model.safetensors"]),
}


def copy_models(out: Path, names: list[str] | None = None) -> dict[str, Any]:
    """Download the models into out/<name>/; returns manifest entries (repo and revision)."""
    from huggingface_hub import HfApi, snapshot_download

    entries = {}
    for name, (repo, files) in MODELS.items():
        if names is not None and name not in names:
            continue
        revision = HfApi().model_info(repo).sha
        LOG.info("Model %s (%s @ %s)", name, repo, revision)
        snapshot_download(repo, revision=revision, local_dir=out / name, allow_patterns=files)
        cache = out / name / ".cache"
        if cache.exists():  # huggingface_hub's download bookkeeping, not needed in the pack
            import shutil

            shutil.rmtree(cache)
        entries[name] = {"repo": repo, "revision": revision}
    return entries
