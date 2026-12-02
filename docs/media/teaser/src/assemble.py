#!/usr/bin/env python3
"""Assemble the teaser videos and GIFs from the screencast frames recorded by prototype/e2e/teaser.spec.ts.

Usage: python3 assemble.py REC_DIR            (writes into docs/media/teaser/)
Needs ffmpeg. Every frame is a real rendered prototype frame; this script only retimes segments (speed factors
below), adds cross-fades, appends the end card and fades back to the first frame so the GIF loops seamlessly.
"""
import json
import pathlib
import subprocess
import sys
import tempfile

FPS = 30
FADE = 0.45
# (segment, playback speed): real interaction, played back faster where nothing new is read
SEGMENTS = [('01-browse', 1.9), ('02-stake', 1.0), ('03-receipt', 1.0), ('04-resolve', 2.5), ('04b-proposed', 1.3), ('05-payout', 1.3)]
END_CARD_S = 3.5
LOOP_TAIL_S = 0.45

OUT = pathlib.Path(__file__).resolve().parent.parent / 'originals'


def run(cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def duration(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(path)],
                       check=True, capture_output=True, text=True)
    return float(r.stdout.strip())


def segment_clip(seg_dir, speed, out):
    meta = json.loads((seg_dir / 'frames.json').read_text())
    frames, end = meta['frames'], meta['end']
    lines = []
    for i, fr in enumerate(frames):
        nxt = frames[i + 1]['ts'] if i + 1 < len(frames) else end
        lines.append(f"file '{seg_dir / fr['f']}'\nduration {max(nxt - fr["ts"], 0.001):.4f}")
    lines.append(f"file '{seg_dir / frames[-1]['f']}'")
    lst = out.with_suffix('.txt')
    lst.write_text('\n'.join(lines) + '\n')
    run(['ffmpeg', '-y', '-f', 'concat', '-safe', '0', '-i', str(lst),
         '-vf', f'setpts=PTS/{speed},fps={FPS},scale=1280:800:flags=lanczos,format=yuv420p',
         '-c:v', 'libx264', '-crf', '10', '-preset', 'medium', str(out)])


def still_clip(png, seconds, out):
    run(['ffmpeg', '-y', '-loop', '1', '-t', f'{seconds}', '-i', str(png),
         '-vf', f'fps={FPS},scale=1280:800:flags=lanczos,format=yuv420p', '-c:v', 'libx264', '-crf', '10', str(out)])


def build(lang, rec):
    tmp = pathlib.Path(tempfile.mkdtemp(prefix=f'teaser-{lang}-'))
    clips = []
    for name, speed in SEGMENTS:
        c = tmp / f'{name}.mp4'
        segment_clip(rec / lang / name, speed, c)
        clips.append(c)
    end = tmp / 'end.mp4'
    still_clip(OUT / f'endcard-{lang}.png', END_CARD_S, end)
    clips.append(end)
    first = tmp / 'first.png'
    run(['ffmpeg', '-y', '-i', str(clips[0]), '-frames:v', '1', str(first)])
    tail = tmp / 'tail.mp4'
    still_clip(first, LOOP_TAIL_S + FADE, tail)
    clips.append(tail)

    durs = [duration(c) for c in clips]
    inputs = sum((['-i', str(c)] for c in clips), [])
    parts, last, offset = [], '[0:v]', 0.0
    for i in range(1, len(clips)):
        offset += durs[i - 1] - FADE
        label = f'[x{i}]'
        parts.append(f'{last}[{i}:v]xfade=transition=fade:duration={FADE}:offset={offset:.3f}{label}')
        last = label
    master = tmp / 'master.mp4'
    run(['ffmpeg', '-y', *inputs, '-filter_complex', ';'.join(parts), '-map', last,
         '-c:v', 'libx264', '-crf', '8', '-preset', 'slow', '-pix_fmt', 'yuv420p', str(master)])

    mp4 = OUT / f'yapbet-teaser-{lang}.mp4'
    webm = OUT / f'yapbet-teaser-{lang}.webm'
    gif = OUT / f'yapbet-teaser-{lang}.gif'
    run(['ffmpeg', '-y', '-i', str(master), '-c:v', 'libx264', '-crf', '16', '-preset', 'slow', '-pix_fmt', 'yuv420p',
         '-movflags', '+faststart', '-an', str(mp4)])
    run(['ffmpeg', '-y', '-i', str(master), '-c:v', 'libvpx-vp9', '-crf', '24', '-b:v', '0', '-row-mt', '1', '-an', str(webm)])
    pal = tmp / 'pal.png'
    vf = 'fps=12,scale=960:-1:flags=lanczos'
    run(['ffmpeg', '-y', '-i', str(master), '-vf', f'{vf},palettegen=max_colors=128:stats_mode=diff', str(pal)])
    run(['ffmpeg', '-y', '-i', str(master), '-i', str(pal), '-lavfi',
         f'{vf}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle', '-loop', '0', str(gif)])
    # poster frame for the contact sheet: the payout moment
    t_payout = sum(durs[:5]) - 5 * FADE + durs[5] * 0.55
    run(['ffmpeg', '-y', '-ss', f'{t_payout:.2f}', '-i', str(master), '-frames:v', '1', str(OUT / f'gif-poster-{lang}.png')])
    total = duration(mp4)
    print(f'{lang}: {total:.1f} s · mp4 {mp4.stat().st_size / 1e6:.2f} MB · webm {webm.stat().st_size / 1e6:.2f} MB · gif {gif.stat().st_size / 1e6:.2f} MB')


if __name__ == '__main__':
    rec_dir = pathlib.Path(sys.argv[1]).resolve()
    for lang in ('ru', 'en'):
        build(lang, rec_dir)
