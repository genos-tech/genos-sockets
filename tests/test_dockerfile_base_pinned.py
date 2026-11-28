"""Railway builds this service from the Dockerfile (MIP-2635), so its base image is what production
runs on: it stays pinned by digest (MIP-2269)."""

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"


def test_every_base_image_is_pinned_by_digest():
    froms = [line for line in DOCKERFILE.read_text().splitlines() if line.startswith("FROM ")]
    assert froms
    for line in froms:
        assert re.search(r"@sha256:[0-9a-f]{64}(\s|$)", line), line
