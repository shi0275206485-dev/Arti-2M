# Arti-2M

**English** | [简体中文](README.zh-CN.md)

[![YouTube channel](https://img.shields.io/badge/YouTube-%40Arti2MMusic-red?logo=youtube)](https://www.youtube.com/@Arti2MMusic)
[![Release](https://img.shields.io/github/v/release/shi0275206485-dev/Arti-2M?include_prereleases)](https://github.com/shi0275206485-dev/Arti-2M/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Turn an idea into a song, and the song into a finished music video, on your own PC with open-source models,
from the first lyric to the YouTube upload. Everything runs on a single 16 GB laptop GPU.

## 🎬 See it in action

Music videos made with Arti-2M are on the **[Arti2M Music YouTube channel](https://www.youtube.com/@Arti2MMusic)**. Subscribe for new MVs.

- [Trap T – Midnight Neon Drive](https://youtu.be/jcGq7NZagKs) (and the [Short](https://youtu.be/_QfkFWGgPUc))
- [Panent ReLive – A Cinematic Journey of Rebirth](https://youtu.be/O_ABTkQAbyE)

## What it does

A local web app (the "MV Agent") acts as the director. It writes songs, plans the storyboard, and checks every
generated frame and clip. A **local LLM** (Unsloth Studio) handles these tasks by default, and Claude is optional as a fallback.
The heavy lifting runs locally too: YuE2 for music, ComfyUI for images and video.

**Music**
- **Music maker**: describe a song, or just pick a category, and the model writes the title, style and lyrics.
- **Click-to-choose settings** instead of long prompts: sub-genre, vocals, language, moods, instruments, tempo, length.
- **Three song sources**: local **YuE2** (default), **Suno** (optional, through its official API), or import your own audio file.
- **Instrumental songs**, no lyrics needed (YuE2's plan → move melody to instrument → render workflow).
- **Cover art** generated automatically for every new song.
- **Categories**: 59 built-in genres / regions / moods, each with a style hint written for the generators.

**Music video**
- **Video modes**: stage performance, story (2–4 locations), visualizer (no people, recurring subjects such as cars), or lyric video.
- **Style presets, aspect ratio** (16:9 / 9:16 / 1:1) and **range** (whole song, first chorus, first 45 s, or any bars).
- **Beat and section analysis** from YuE2's score or from audio alone, plus Demucs stems and singer identification.
- **Real lyric timing**: Whisper on the vocal stem finds when each line and word is actually sung.
- **Storyboard editor**: timeline, per-shot editing, split / merge / lock, one-sentence revisions by the model, and a still-frame animatic, all before anything is rendered.
- **Continuity rules**: fixed characters and positions, varied camera angles between cuts, and each shot picking up where the last one ended.
- **Cast library**: save a character and reuse the same face in later MVs.
- **Frames** with Qwen image models; **video** with LTX-2.3 image-to-video and audio-driven lip-sync, or MiniMax H3.
- **Automatic quality checks**: a vision model reviews every frame and clip and retries failures with corrected prompts.
- **Post-production**: karaoke captions, beat-synced pulse and punch-in, transitions, colour grades, 1080p upscale.
- **Publish to YouTube**: generated title, description, tags, thumbnail and a vertical Shorts cut; upload through the API or by hand.
- **Two run modes**: review at each key step, or fully automatic.

**Web app**
- **Navigation**: Music maker · Music Lib · MV maker · MV Lib · Cast · Settings, with a bottom player.
- **Language**: English / Chinese interface.

## Pipeline

```
idea / category ──► LLM writes song ──► YuE2 / Suno / upload ──► audio/song.wav (+ score.abc)
                                                                        │
           ┌────────────────────────────────────────────────────────────┘
           ▼
  beat, section & lyric-timing analysis ─► concept & member refs ─► storyboard (editable)
           │
           ▼
  first frames (Qwen) ─► video clips (LTX-2.3 / H3) ─► beat-synced assembly + captions ─► YouTube
           │ QC                 │ QC
```

## Requirements

| | |
|---|---|
| OS | Windows 10/11 with **WSL 2** (Ubuntu) |
| GPU | NVIDIA, **16 GB VRAM** tested (RTX 5080 Laptop; Blackwell needs PyTorch cu128+) |
| RAM | 32 GB recommended (video rendering uses ~20 GB) |
| Music | [YuE2](https://github.com/multimodal-art-projection/YuE) installed in WSL (`~/AI-Music/YuE`), run with `--low-vram --budget 8` |
| Images / video | [ComfyUI](https://www.comfy.org/) (Desktop) with Qwen image, LTX-2.3 (and optionally MiniMax H3) models |
| Tools | Python 3.13, `ffmpeg` on PATH |
| LLM | [Unsloth Studio](https://unsloth.ai/) with a local model (tested: Gemma 4 26B-A4B), **or** an Anthropic API key, or both |
| Optional | A Suno account; a Google Cloud OAuth client for API upload to YouTube |

YuE2, ComfyUI and the local LLM share the GPU and take turns: the agent stops or unloads one before starting the next.

## Quick start

```bat
git clone https://github.com/shi0275206485-dev/Arti-2M.git
cd Arti-2M
python -m venv --system-site-packages .venv
.venv\Scripts\pip install -r requirements.txt
start_webagent.bat
```

1. Your browser opens **http://127.0.0.1:8700**. The server listens on this machine only.
2. Go to **Settings**: connect Unsloth Studio (address, API key, model) and/or paste an Anthropic API key.
3. **Music maker**: pick a category or describe a song → let the model write it → adjust settings → generate.
4. **MV maker**: pick a song from the library, choose a video mode, style and aspect ratio, add visual ideas (optional) → **Start**.
5. When the MV is done: **Publish to YouTube** prepares the title, description, thumbnail and Shorts cut.

Missing ComfyUI models can be downloaded from a template's model list:
`python scripts/fetch_models.py <template-name> [--dry-run]`.

## Command-line scripts

Everything the web app does is also available as a script (run from the project root, or pass `--root <folder>`):

```bash
python scripts/gen_music.py --id city --style "Mandopop ballad, piano, female vocal, 76 BPM" --lyrics-file lyrics.txt
python scripts/gen_music.py --id calm --style "warm solo piano, 72 BPM" --instrumental
python scripts/suno_music.py login | status | generate ... | download <id> [--confirm] | import <file>
python scripts/analyze_audio.py audio/song.wav [--stems]
python scripts/lyrics_align.py [--write-fix]
python scripts/singer_id.py
python scripts/build_shots.py
python scripts/gen_frames.py --range s001-s013
python scripts/gen_videos.py --range s001-s013
python scripts/captions.py --style classic
python scripts/beat_fx.py --pulse 0.5 --punch 0.5
python scripts/assemble.py --shots shots/shots.json --audio audio/song.wav --captions output/captions.ass --out output/mv.mp4
python scripts/youtube_api.py login
python scripts/comfy_server.py start | status | stop
```

## Project layout

```
scripts/      pipeline scripts (music, analysis, lyric timing, frames, videos, assembly, captions, Suno and YouTube clients)
webagent/     the web app: FastAPI server, LLM "brain" (local or Claude), job engine, storyboard, publishing, static UI
workflows/    ComfyUI workflows in API format + workflow library
shots/        example shot design (shot_design.py), members and reference images
data/         built-in categories (genres_builtin.json) and MV style presets (mv_styles.json)
CLAUDE.md     detailed working notes (Chinese): hardware, conventions, lessons learned
```

Generated media (`songs/`, `projects/`, `music/`, `audio/`, `clips/`, `output/` …) and credentials
(`.suno/`, `.spotify/`, `.youtube/`, `.llm/`) are kept out of the repository by `.gitignore`.

## License

The code in this repository is released under the [MIT License](LICENSE).

## Notes

- **Third-party licenses**: the MIT license covers this repository's code only. Model weights (YuE2, Qwen, LTX-2.3, MiniMax, Demucs, Whisper, Gemma …) and third-party services (Claude, Suno, YouTube) have their own licenses and terms. Check them before using generated content commercially.
- **Song rights**: songs from Suno's free plan can't be used commercially, and uploaded audio must be yours to use. The publish panel shows a rights note for each song source.
- **Suno**: download credits are only spent after you explicitly approve each download. Free-plan limits are respected; the app never works around them.
- **YouTube**: uploads are private by default and marked as AI-generated content. Videos uploaded from an unverified Google Cloud project stay private until you publish them in YouTube Studio.
- **AI output**: generated music and video can contain artifacts, and instrumental tracks are not guaranteed to be vocal-free. Check before you publish.
