"""Pipeline step 3: visual location of images that carry no location metadata (docs/VISUAL.md).

pack.py   the reference pack: Major TOM DINOv2 embeddings, FAISS index, reference imagery
step.py   the pipeline step
"""

from app.services.visual.step import VisualStep

__all__ = ["VisualStep"]
