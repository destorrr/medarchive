"""Inspect text, margins and the actual rasterised table edges."""

import json
import re
import subprocess as sp
import sys
from pathlib import Path

import fitz
from PIL import Image

out = Path(sys.argv[1]).resolve()
render = out / "render"
render.mkdir(exist_ok=True)
with (out / "pdf.jsonl").open("w") as stream:
    for pdf in sorted(out.glob("*.pdf")):
        base = render / pdf.stem
        sp.run(["pdftoppm", "-png", "-scale-to", "1500", str(pdf), str(base)], check=True)
        with fitz.open(pdf) as doc:
            ids = []
            for n, page in enumerate(doc, 1):
                file = next(
                    f
                    for f in render.glob(pdf.stem + "-*.png")
                    if f.stem.rsplit("-", 1)[0] == pdf.stem and int(f.stem.split("-")[-1]) == n
                )
                with Image.open(file) as im:
                    gray = im.convert("L")
                    x, y, r, d = gray.point(lambda p: 255 if p < 225 else 0).getbbox()
                    w, h = im.size
                    mm = page.rect.width / w * 25.4 / 72
                    text = page.get_text()

                    # Exclude the title. Long runs near the outside edges locate the two vertical strokes.
                    def darkness(x):
                        return max(
                            (
                                sum(255 - gray.getpixel((col, row)) for row in range(y, d)) / (d - y)
                                for col in range(x - 2, x + 3)
                            )
                        )

                    numbers = re.findall("P07-(5[0-9]{2})-", text)
                    ids += numbers
                    data = dict(
                        pdf=pdf.name,
                        page=n,
                        image=str(file.relative_to(out)),
                        points=[round(page.rect.width, 2), round(page.rect.height, 2)],
                        margins_mm=[round(v * mm, 2) for v in [x, y, w - r, h - d]],
                        xmax_pt=round(max(word[2] for word in page.get_text("words")), 2),
                        rows=len(numbers),
                        header=text.count("Номер карты"),
                        total=text.count("Всего карт"),
                        X=text.count("X"),
                        edges=[round(darkness(col), 1) for col in [x, r - 1]],
                    )
                    print(json.dumps(data), file=stream)
            if pdf.stem != "picker":
                assert sorted(ids) == [str(i) for i in range(501, 519)], ids
