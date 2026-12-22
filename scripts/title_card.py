"""Poster-style text overlay (ASS) for the finished cut: a wide-spaced title at the top and up to three lines of
small text at the bottom (under the title when lyric captions use the bottom). assemble.py --overlay burns it in.

    python scripts/title_card.py --title "Midnight" [--line "..." x3] [--width 1920 --height 1080]
        [--dur 85.2] [--when always|start] [--top-lines] [--out output/title.ass]

when: always = the whole cut (fades in over the first second); start = the first 8 s, then fades out.
Latin titles are upper-cased and set in Bahnschrift; text with CJK characters uses Microsoft YaHei Light.
"""
import argparse
import re
from pathlib import Path

CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")


def ts(t):
    t = max(0.0, t)
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def esc(s):
    return s.replace("{", "(").replace("}", ")").replace("\\", "/").strip()


def build(title, lines, W, H, dur, when="always", top_lines=False):
    short = min(W, H)
    t_cjk = bool(CJK.search(title))
    l_cjk = any(CJK.search(x) for x in lines)
    tfont = "Microsoft YaHei Light" if t_cjk else "Bahnschrift"
    lfont = "Microsoft YaHei Light" if l_cjk else "Bahnschrift"
    tsize = round(short * (0.05 if t_cjk else 0.056))
    lsize = round(short * 0.023)
    tsp = round(tsize * (0.35 if t_cjk else 0.55))      # wide letter spacing, the poster look
    lsp = round(lsize * (0.15 if l_cjk else 0.18))
    mv_top, mv_bot = round(H * 0.065), round(H * 0.06)
    # title fits the width: shrink if the spaced-out text would run past 88% of it
    est = len(title) * (tsize * (1.0 if t_cjk else 0.62) + tsp)
    if est > W * 0.88:
        k = W * 0.88 / est
        tsize, tsp = max(12, round(tsize * k)), round(tsp * k)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{tfont},{tsize},&H00FFFFFF,&H00FFFFFF,&H70000000,&HA0000000,0,0,0,0,100,100,{tsp},0,1,{max(1, round(short * 0.0025))},0,8,{round(W * 0.05)},{round(W * 0.05)},{mv_top},1
Style: Lines,{lfont},{lsize},&H18FFFFFF,&H18FFFFFF,&H60000000,&HA0000000,0,0,0,0,100,100,{lsp},0,1,{max(1, round(short * 0.0022))},0,{8 if top_lines else 2},{round(W * 0.08)},{round(W * 0.08)},{mv_top + round(tsize * 1.6) if top_lines else mv_bot},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    end = dur if when == "always" else min(dur, 8.0)
    fad = r"{\fad(900,0)\blur3}" if when == "always" else r"{\fad(900,1000)\blur3}"   # blur softens the outline
    ev = []
    if title.strip():
        t = esc(title) if t_cjk else esc(title).upper()
        ev.append(f"Dialogue: 0,{ts(0)},{ts(end)},Title,,0,0,0,,{fad}{t}")
    ls = [esc(x) for x in lines if x and x.strip()][:3]
    if ls:
        ev.append(f"Dialogue: 0,{ts(0.4)},{ts(end)},Lines,,0,0,0,,{fad}" + r"\N".join(ls))
    return head + "\n".join(ev) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--title", default="")
    ap.add_argument("--line", action="append", default=[], help="small text line (up to 3)")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    ap.add_argument("--dur", type=float, required=True, help="length of the cut (s)")
    ap.add_argument("--when", choices=("always", "start"), default="always")
    ap.add_argument("--top-lines", action="store_true", help="small lines under the title (captions use the bottom)")
    ap.add_argument("--out", default="output/title.ass")
    a = ap.parse_args()
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(a.title, a.line, a.width, a.height, a.dur, a.when, a.top_lines), encoding="utf-8")
    print(f"overlay: {a.title!r} + {len([x for x in a.line if x.strip()])} lines ({a.when}) -> {out}")


if __name__ == "__main__":
    main()
