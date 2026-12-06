"""Location test set: real and synthetic images with known footprints, and its evaluation.

    python -m testset.build      # download sources, write images + manifest.jsonl (TESTSET_DIR)
    python -m testset.evaluate   # run the metadata step on every item, write report.md

Not part of the application: development tooling, run in the backend container. See
docs/TESTSET.md for what is in the set and how the ground truth was obtained.
"""
