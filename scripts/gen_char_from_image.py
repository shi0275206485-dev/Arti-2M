"""Reference portraits of a character redrawn from the user's own picture (Qwen Image 2.1 edit, 1 image).

Usage (run inside the character's folder, cast/<id>/):
    python scripts/gen_char_from_image.py --image source.png --prompt-file edit_prompt.txt [--n 3] [--start 1] \
        [--seed-base 10] [--workflow <qwen edit1 API json>]

Writes shots/refs/char_cand<start..start+n-1>.png (1024 x 1024). Candidate 0 is the uploaded picture itself
(cast.save_source); these are the same character on a plain background, front-facing, framed like the other
portraits, so later frames edited from the chosen one keep the character.
"""
import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from comfy_client import download_outputs, submit, upload, wait  # noqa: E402
from wf_bindings import DEFAULTS, fill, load_role  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default="source.png")
    ap.add_argument("--prompt-file", required=True)
    ap.add_argument("--workflow", help="API workflow with the built-in edit1 node ids (default: the edit1 role)")
    ap.add_argument("--host", default="127.0.0.1:8188")
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--start", type=int, default=1)
    ap.add_argument("--seed-base", type=int, default=10)
    ap.add_argument("--size", type=int, default=1024)
    args = ap.parse_args()

    if args.workflow:
        base, b = json.loads(Path(args.workflow).read_text(encoding="utf-8")), DEFAULTS["edit1"]
    else:
        base, b = load_role("edit1")
    prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    print(f"prompt: {prompt}", flush=True)
    out = Path("shots/refs")
    out.mkdir(parents=True, exist_ok=True)
    client = str(uuid.uuid4())
    image = upload(args.host, args.image)
    for i in range(args.n):
        k = args.start + i
        wf = fill(json.loads(json.dumps(base)), b, {
            "prompt": prompt, "seed": args.seed_base + i, "width": args.size, "height": args.size,
            "image1": image, "output": "ai-mv/char_from_image"})
        saved = download_outputs(args.host, wait(args.host, submit(args.host, wf, client)), out, "_char_tmp")
        dest = out / f"char_cand{k}.png"
        if dest.exists():
            dest.unlink()
        saved[0].rename(dest)
        print(f"cand{k} -> {dest}", flush=True)


if __name__ == "__main__":
    main()
