#!/usr/bin/env python3
"""Write ../contact-sheet.html (owner review) and register its PNG render in renders.json. Run after assemble.py."""
import html
import json
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'originals'
os.chdir(ROOT)
SCENES = [('01-community-feed', '1. Community market feed'), ('02-market-details', '2. Market details'),
          ('03-placing-yap-prediction', '3. Placing a YAP prediction'), ('04-prediction-receipt', '4. Prediction receipt'),
          ('05-resolved-market-payout', '5. Resolved market with payout'), ('06-person-to-person-challenge', '6. Person-to-person challenge'),
          ('07-yap-wallet-and-history', '7. YAP wallet and history'), ('08-leaderboard', '8. Leaderboard'),
          ('09-wallet-after-payout', '+ Wallet after the payout')]
SLOGANS = ['Пиздеть — не мешки ворочать. Но теперь платно.', 'Не согласен? Создавай рынок.',
           'Каждый дейлик — инвестиционная возможность.', 'Коллективный разум. Коллективная подлива.',
           'Экономика настоящая. Ценность сомнительная.', 'Твой прогноз. Твои койны. Твои проблемы.']


def grid(lang, dev):
    cls = 'desk' if dev == 'desktop' else 'mob'
    figs = ''.join(f'<figure><img src="screens/{lang}/{dev}/{f}.png"><figcaption>{c}</figcaption></figure>' for f, c in SCENES)
    return f'<div class="grid {cls}">{figs}</div>'


def mb(name):
    return f'{pathlib.Path(name).stat().st_size / 1e6:.2f} MB'


def gif_fig(lang):
    return (f'<figure><img class="anim" src="yapbet-teaser-{lang}.gif" data-static="gif-poster-{lang}.png"><figcaption>{lang.upper()} · '
            f'yapbet-teaser-{lang}.gif ({mb(f"yapbet-teaser-{lang}.gif")}) · MP4 {mb(f"yapbet-teaser-{lang}.mp4")} · '
            f'WebM {mb(f"yapbet-teaser-{lang}.webm")}</figcaption></figure>')


slogan_figs = ''.join(f'<figure><img src="slogans/slogan-{i}.png"><figcaption>slogan-{i} — {html.escape(s)}</figcaption></figure>'
                      for i, s in enumerate(SLOGANS, 1))
page = f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><title>YapBet teaser — contact sheet</title>
<link rel="stylesheet" href="../src/promo.css">
<style>
 body {{ overflow: auto; padding: 48px 56px 80px; max-width: 2200px; }}
 h2 {{ font: 700 26px 'IBM Plex Serif', serif; margin: 44px 0 14px; }}
 p.lead {{ color: var(--ink-2); max-width: 1100px; margin-top: 10px; line-height: 1.5; }}
 .grid {{ display: grid; gap: 22px; }} .grid.desk {{ grid-template-columns: repeat(3, 1fr); }} .grid.mob {{ grid-template-columns: repeat(9, 1fr); }}
 .grid.two {{ grid-template-columns: repeat(2, 1fr); }} .grid.three {{ grid-template-columns: repeat(3, 1fr); }} .grid.six {{ grid-template-columns: repeat(6, 1fr); }}
 figure {{ margin: 0; }} figure img {{ width: 100%; display: block; border: 1px solid var(--rule); border-radius: 10px; background: #fff; }}
 figcaption {{ font: 600 14px 'IBM Plex Sans', sans-serif; color: var(--ink-2); margin-top: 6px; }}
 .chip {{ margin-top: 14px; }}
</style></head><body>
<div class="brand"><span data-logo="40"></span>YapBet · teaser contact sheet</div>
<p class="lead">For owner review. Every product frame is the real prototype (YapChain-first refresh) rendered in Chromium; all people, communities and transactions are fictional, and every YAP transaction is simulated (mock test-network ids, nothing sent to YapChain). Meme content is teaser-only and does not change the market policy. Mentions of Claude are jokes and imply no affiliation with or endorsement by Anthropic.</p>
<span class="chip"><span data-coin="16"></span>Prototype · simulated test-network YAP · no money value</span>
<h2>Promotional GIFs (README, ≈22 s, loop)</h2>
<div class="grid two">{gif_fig("ru")}{gif_fig("en")}</div>
<h2>Static covers (1280×640, @2x)</h2>
<div class="grid three">
 <figure><img src="covers/cover-ru-main.png"><figcaption>cover-ru-main — «Зарабатывай на чужих проёбах.»</figcaption></figure>
 <figure><img src="covers/cover-en-main.png"><figcaption>cover-en-main — “Put your YAP where your mouth is.”</figcaption></figure>
 <figure><img src="covers/cover-ru-daily.png"><figcaption>cover-ru-daily — «Каждый дейлик — инвестиционная возможность.»</figcaption></figure>
</div>
<h2>Slogan cards (1080×1080)</h2>
<div class="grid six">{slogan_figs}</div>
<h2>End cards (video final frame)</h2>
<div class="grid two"><figure><img src="endcard-ru.png"><figcaption>endcard-ru</figcaption></figure><figure><img src="endcard-en.png"><figcaption>endcard-en</figcaption></figure></div>
<h2>Screenshots · RU · desktop (1440×900 @2x)</h2>{grid("ru", "desktop")}
<h2>Screenshots · RU · mobile (390×844 @3x)</h2>{grid("ru", "mobile")}
<h2>Screenshots · EN · desktop</h2>{grid("en", "desktop")}
<h2>Screenshots · EN · mobile</h2>{grid("en", "mobile")}
<script src="../src/logo.js"></script>
<script>if (new URLSearchParams(location.search).has('static')) for (const i of document.querySelectorAll('img.anim')) i.src = i.dataset.static;</script>
</body></html>'''
pathlib.Path('contact-sheet.html').write_text(page)
renders = [j for j in json.load(open('../src/renders.json')) if 'contact' not in j['out']]
renders.append(dict(html='../originals/contact-sheet.html?static=1', out='../originals/contact-sheet.png', width=2200, height=1200, scale=1, full=True))
json.dump(renders, open('../src/renders.json', 'w'), ensure_ascii=False, indent=1)
print('ok contact-sheet.html')
