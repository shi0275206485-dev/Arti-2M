"""Side and back views of a character, edited from its confirmed front portrait (Qwen Image 2.1 edit, 1 image).

Usage (run inside the character's folder, cast/<id>/):
    python scripts/gen_views.py --ref ref.png --noun fox --category animal [--n 2] [--seed-base 30] \
        [--workflow <qwen edit1 API json>]

Writes views/side_cand<k>.png and views/back_cand<k>.png. Editing from the front portrait (instead of drawing new
images from the text) keeps the same face / fur / outfit; gen_frames.py later passes the side or back view instead
of the front portrait for side-profile and from-behind shots.
"""
import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import DEFAULTS, fill, load_role  # noqa: E402

PERSON = {"human", "cartoon"}
VIEWS = {
    "side": "shown in a full side profile view facing to the left, the camera at its side",
    "back": "seen directly from behind, its back to the camera, the back of the head and body clearly visible",
}


def prompt(view, noun, category):
    person = category in PERSON
    frame = "head and upper body" if person else f"the whole {noun}, fully visible and centered"
    keep = ("same face, hairstyle, hair colour and outfit" if person
            else "same species, body shape, proportions, colours, markings and accessories")
    return (f"The same {noun} as in image 1, {VIEWS[view]}, {frame}. Keep the character identical to image 1: "
            f"{keep}, same art style and rendering as image 1. Even soft studio lighting, plain dark grey "
            "background, sharp focus, one single view of one character, no text, no watermark.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ref", default="ref.png")
    ap.add_argument("--noun", default="woman")
    ap.add_argument("--category", default="human")
    ap.add_argument("--workflow", help="API workflow with the built-in edit1 node ids (default: the edit1 role)")
    ap.add_argument("--host", default="127.0.0.1:8188")
    ap.add_argument("--n", type=int, default=2)
    ap.add_argument("--seed-base", type=int, default=30)
    ap.add_argument("--only", choices=list(VIEWS))
    ap.add_argument("--size", type=int, default=1024)
    args = ap.parse_args()

    if args.workflow:
        base, b = json.loads(Path(args.workflow).read_text(encoding="utf-8")), DEFAULTS["edit1"]
    else:
        base, b = load_role("edit1")
    out = Path("views")
    out.mkdir(exist_ok=True)
    client = str(uuid.uuid4())
    image = upload(args.host, args.ref)
    for vi, view in enumerate(VIEWS):
        if args.only and view != args.only:
            continue
        for k in range(args.n):
            wf = fill(json.loads(json.dumps(base)), b, {
                "prompt": prompt(view, args.noun, args.category), "seed": args.seed_base + vi * 100 + k,
                "width": args.size, "height": args.size, "image1": image, "output": f"ai-mv/view_{view}"})
            saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, client)), out, f"_{view}_tmp")
            dest = out / f"{view}_cand{k}.png"
            if dest.exists():
                dest.unlink()
            saved[0].rename(dest)
            print(f"view {view} cand{k} -> {dest}", flush=True)


if __name__ == "__main__":
    main()
