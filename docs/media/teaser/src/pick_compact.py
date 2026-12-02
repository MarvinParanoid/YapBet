#!/usr/bin/env python3
"""Copy the compact GitHub selection from originals/ (local, git-ignored) into docs/media/teaser/.

Committed set: both GIFs, three desktop and two mobile screenshots (English UI; desktop at 1440 px, mobile at
780 px wide) and one cover. Everything else (video originals, all 36 screenshots, other covers, slogan cards,
contact sheet) stays in originals/ and in the review zip."""
import pathlib
import shutil

from PIL import Image

TEASER = pathlib.Path(__file__).resolve().parent.parent
ORIG = TEASER / 'originals'
PICKS = [
    ('screens/en/desktop/01-community-feed.png', 'screens/desktop-community-feed.png', 1440),
    ('screens/en/desktop/05-resolved-market-payout.png', 'screens/desktop-resolved-payout.png', 1440),
    ('screens/en/desktop/07-yap-wallet-and-history.png', 'screens/desktop-yap-wallet.png', 1440),
    ('screens/en/mobile/03-placing-yap-prediction.png', 'screens/mobile-yap-prediction.png', 780),
    ('screens/en/mobile/06-person-to-person-challenge.png', 'screens/mobile-challenge.png', 780),
    ('covers/cover-en-main.png', 'cover.png', 1280),
]

for gif in ('yapbet-teaser-ru.gif', 'yapbet-teaser-en.gif'):
    shutil.copyfile(ORIG / gif, TEASER / gif)
for src, dst, width in PICKS:
    im = Image.open(ORIG / src)
    if im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    out = TEASER / dst
    out.parent.mkdir(exist_ok=True)
    im.convert('RGB').save(out, optimize=True)
total = sum(p.stat().st_size for p in TEASER.glob('*.gif')) + sum((TEASER / d).stat().st_size for _, d, _ in PICKS)
print(f'compact set: {total / 1e6:.1f} MB')
