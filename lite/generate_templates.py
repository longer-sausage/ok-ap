"""Compile the COCO atlas to small, read-only tables for the native detector."""

import argparse
import json
from pathlib import Path

from PIL import Image, ImageFilter

ASSETS = Path(__file__).resolve().parents[1] / "assets"
NAMES = (
    "skip_dialog",
    "tutorial_arrow_right",
    "dialog_remember_uncheck",
    "dialog_remember_check",
    "confirm_button_2",
    "star_link_icon",
)


def contrast_pairs(patch):
    """Pick six separated local edges so a flat patch fails after four pixel reads."""
    width, height = patch.size
    pixels = patch.load()
    candidates = []
    for y in range(height):
        for x in range(width):
            for dx, dy in ((4, 0), (0, 4), (3, 3), (-3, 3)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and ny < height:
                    diff = pixels[x, y] - pixels[nx, ny]
                    edge = (x, y, nx, ny) if diff > 0 else (nx, ny, x, y)
                    candidates.append((abs(diff), edge))
    picked = []
    radius = max(3, min(width, height) // 5)
    for diff, (x, y, nx, ny) in sorted(candidates, reverse=True):
        if all((x - ex) ** 2 + (y - ey) ** 2 >= radius**2 for ex, ey, *_ in picked):
            picked.append((x, y, nx, ny, max(12, diff // 4)))
            if len(picked) == 6:
                return picked
    raise ValueError("Insufficient independent edges in atlas patch")


def array(name, data):
    values = list(data)
    rows = [", ".join(map(str, values[i : i + 24])) for i in range(0, len(values), 24)]
    return f"constexpr unsigned char {name}[] = {{\n    " + ",\n    ".join(rows) + "\n};"


def generate():
    atlas = json.loads((ASSETS / "coco_annotations.json").read_text(encoding="utf-8"))
    names = {cat["id"]: cat["name"] for cat in atlas["categories"]}
    images = {image["id"]: image for image in atlas["images"]}
    patches = {}
    for ann in atlas["annotations"]:
        name = names[ann["category_id"]]
        if name not in (*NAMES, "treasure_icon"):
            continue
        if name in patches:
            raise ValueError(f"Ambiguous atlas category: {name}")
        record = images[ann["image_id"]]
        x, y, w, h = ann["bbox"]
        with Image.open(ASSETS / record["file_name"]) as source:
            if source.size != (1920, 1080) or not (0 <= x < x + w <= 1920 and 0 <= y < y + h <= 1080):
                raise ValueError(f"Unexpected atlas geometry for {name}")
            patches[name] = ((x, y, w, h), source.crop((x, y, x + w, y + h)).convert("RGB"))

    data, rows = [], []
    fixtures, fixture_rows = [], []
    for name in NAMES:
        box, rgb = patches[name]
        gray = rgb.convert("L")
        w, h = gray.size
        step = (max(w, h) + 17) // 18
        soft = gray.filter(ImageFilter.GaussianBlur(0.8))
        views = [("sharp", gray), ("soft", soft)]
        references = []
        for suffix, image in views:
            samples = [image.getpixel((x, y)) for y in range(0, h, step) for x in range(0, w, step)]
            table = f"{name}_{suffix}"
            data.append(array(table, samples))
            count = len(samples)
            total = sum(samples)
            energy = count * sum(v * v for v in samples) - total * total
            references.append(f"{{{table}, {total}, {energy}.0}}")
        edges = ", ".join("{" + ", ".join(map(str, edge)) + "}" for edge in contrast_pairs(gray))
        geometry = "{" + ", ".join(map(str, box)) + "}"
        data.append(f"constexpr Reference {name}_references[] = {{{', '.join(references)}}};")
        interior = {"dialog_remember_uncheck": "Empty", "dialog_remember_check": "Marked"}.get(name, "Any")
        rows.append(
            f'    {{"{name}", {geometry}, {{{edges}}}, {step}, {count}, Interior::{interior}, {name}_references}}'
        )
        fixtures.append(array(f"{name}_rgb", rgb.tobytes()))
        fixture_rows.append(f'    {{"{name}", {geometry}, {name}_rgb}}')

    # The test uses the original RGB pixels, including an unrelated game UI element.
    # The entire fixture branch is excluded when compiling the application.
    negative = patches["treasure_icon"][1].resize((64, 64), Image.Resampling.BILINEAR)
    fixtures.append(array("negativeRgb", negative.tobytes()))
    data.append("constexpr Pattern patterns[] = {\n" + ",\n".join(rows) + "\n};")
    fixtures.append("constexpr Fixture fixtures[] = {\n" + ",\n".join(fixture_rows) + "\n};")
    return (
        "// Generated from assets/coco_annotations.json.\n#ifdef LITE_TEMPLATE_TEST\n"
        + "\n".join(fixtures)
        + "\n#else\n"
        + "\n".join(data)
        + "\n#endif\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    output = parser.parse_args().output
    generated = generate()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(generated, encoding="ascii")
