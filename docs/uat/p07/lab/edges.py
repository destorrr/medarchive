"""Vector clip boundary and vertical table strokes. Units are PDF points."""

import json
import sys
from pathlib import Path

import fitz

out = Path(sys.argv[1]).resolve()
prior = Path(__file__).resolve().parent.parent / "P2-register.pdf"
with (out / "vectors.jsonl").open("w") as stream:
    for pdf in [prior, out / "A4.pdf", out / "A4-125.pdf", out / "Letter.pdf"]:
        with fitz.open(pdf) as doc:
            for n, page in enumerate(doc, 1):
                drawings = page.get_drawings(extended=True)
                clip = next(d["scissor"] for d in drawings if d["type"] == "clip")
                lines = [
                    d["rect"]
                    for d in drawings
                    if d.get("rect")
                    and d["rect"].x0 > 500
                    and 0 < d["rect"].width < 2
                    and d["rect"].height > 5
                ]
                assert lines
                edge = max(lines, key=lambda d: d.x1)
                result = dict(
                    pdf=pdf.name,
                    page=n,
                    x0=edge.x0,
                    x1=edge.x1,
                    limit=clip.x1,
                    width=edge.width,
                    remaining=clip.x1 - edge.x0,
                    clipped=edge.x1 - clip.x1,
                )
                print(json.dumps(result), file=stream)
