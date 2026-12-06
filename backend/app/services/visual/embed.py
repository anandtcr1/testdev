"""DINOv2 embeddings, computed exactly as Major TOM computed the pack's reference vectors.

The model is loaded from the pack (models/dinov2-large), never downloaded. The image processor
is the model's own (resize to 256, centre crop 224, ImageNet normalisation) and the embedding is
the mean of the last layer's tokens, L2-normalised. Re-embedding the pack's own imagery this way
gives cosine 0.97-0.98 to the stored vectors (the remainder is the pack imagery's JPEG and 8-bit
rounding).
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np

from app.services.visual.pack import EMBEDDING_DIM, normalise

LOG = logging.getLogger(__name__)
BATCH = 16


class Embedder:
    """DINOv2 on the CPU (or a GPU if torch sees one)."""

    def __init__(self, model_dir: Path, threads: int) -> None:
        import torch
        from transformers import AutoImageProcessor, AutoModel

        if threads > 0:
            torch.set_num_threads(threads)
        t0 = time.monotonic()
        # use_fast=False: the processor the stored vectors were checked against
        self.processor = AutoImageProcessor.from_pretrained(model_dir, local_files_only=True, use_fast=False)
        self.model = AutoModel.from_pretrained(model_dir, local_files_only=True).eval()
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model.to(self.device)
        LOG.info("Loaded %s on %s in %.1f s", model_dir.name, self.device, time.monotonic() - t0)

    def embed(self, inputs: list[np.ndarray]) -> np.ndarray:
        """(n, 1024) unit vectors for n images given as (3, H, W) float32 arrays in 0..1."""
        import torch

        if not inputs:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        out = []
        for start in range(0, len(inputs), BATCH):
            batch = [torch.from_numpy(x) for x in inputs[start : start + BATCH]]
            pixels = self.processor(batch, return_tensors="pt", do_rescale=False)["pixel_values"]
            with torch.inference_mode():
                hidden = self.model(pixel_values=pixels.to(self.device)).last_hidden_state
            out.append(hidden.mean(dim=1).float().cpu().numpy())
        return normalise(np.concatenate(out))
