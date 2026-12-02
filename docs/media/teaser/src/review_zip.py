#!/usr/bin/env python3
"""Build YapBet-teaser-review.zip for the owner's visual review (outside the repository by default).

Usage: python3 review_zip.py [OUT_ZIP]   (default: ~/Projects/YapBet-teaser-review.zip)"""
import pathlib
import sys
import zipfile

TEASER = pathlib.Path(__file__).resolve().parent.parent
ORIG = TEASER / 'originals'
out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path.home() / 'Projects' / 'YapBet-teaser-review.zip')

entries = [(ORIG / 'contact-sheet.png', 'contact-sheet.png'),
           (ORIG / 'yapbet-teaser-ru.gif', 'gif/yapbet-teaser-ru.gif'),
           (ORIG / 'yapbet-teaser-en.gif', 'gif/yapbet-teaser-en.gif'),
           (TEASER / 'README-preview.md', 'README-preview.md'),
           (TEASER / 'REPORT.md', 'REPORT.md')]
entries += [(p, f'screenshots/{p.relative_to(ORIG / "screens")}') for p in sorted((ORIG / 'screens').rglob('*.png'))]
entries += [(p, f'covers/{p.name}') for p in sorted((ORIG / 'covers').glob('*.png'))]
entries += [(ORIG / f'endcard-{lang}.png', f'covers/endcard-{lang}.png') for lang in ('ru', 'en')]
entries += [(p, f'slogans/{p.name}') for p in sorted((ORIG / 'slogans').glob('*.png'))]

with zipfile.ZipFile(out, 'w', compression=zipfile.ZIP_DEFLATED) as z:
    for src, name in entries:
        z.write(src, f'YapBet-teaser-review/{name}')
print(f'{out} · {len(entries)} files · {out.stat().st_size / 1e6:.1f} MB')
