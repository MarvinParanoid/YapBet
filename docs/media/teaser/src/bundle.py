#!/usr/bin/env python3
"""Build ../teaser-review.html: one self-contained page with every teaser asset embedded (fonts, screenshots,
covers, cards, MP4 videos). Screenshots are re-encoded as WebP at display resolution; originals stay in the folder.
Run after assemble.py. Needs Pillow with WebP support."""
import base64
import html
import io
import pathlib

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent / 'originals'
PROTO = ROOT.parents[3] / 'demo' / 'node_modules' / '@fontsource'


def b64(data):
    return base64.b64encode(data).decode()


def img(path, width=None, quality=86):
    im = Image.open(ROOT / path).convert('RGB')
    if width and im.width > width:
        im = im.resize((width, round(im.height * width / im.width)), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, 'WEBP', quality=quality, method=6)
    return f'data:image/webp;base64,{b64(buf.getvalue())}'


def video(path):
    return f'data:video/mp4;base64,{b64((ROOT / path).read_bytes())}'


def font(pkg, file):
    return f'data:font/woff2;base64,{b64((PROTO / pkg / "files" / file).read_bytes())}'


FONTS = ''.join(
    f"@font-face{{font-family:'{fam}';font-weight:{w};src:url({font(pkg, f'{pkg}-{sub}-{w}-normal.woff2')}) format('woff2');unicode-range:{rng}}}"
    for fam, pkg, weights in [('IBM Plex Serif', 'ibm-plex-serif', [700]), ('IBM Plex Sans', 'ibm-plex-sans', [400, 600]),
                              ('IBM Plex Mono', 'ibm-plex-mono', [600])]
    for w in weights
    for sub, rng in [('latin', 'U+0000-00FF,U+2000-206F'), ('cyrillic', 'U+0400-04FF')]
)

SCENES = [('01-community-feed', 'Лента рынков сообщества', 'Community market feed'),
          ('02-market-details', 'Карточка рынка', 'Market details'),
          ('03-placing-yap-prediction', 'Ставка YAP', 'Placing a YAP prediction'),
          ('04-prediction-receipt', 'Квитанция о прогнозе', 'Prediction receipt'),
          ('05-resolved-market-payout', 'Рынок решён, выплата', 'Resolved market with payout'),
          ('06-person-to-person-challenge', 'Вызов один на один', 'Person-to-person challenge'),
          ('07-yap-wallet-and-history', 'Кошелёк YAP и история', 'YAP wallet and history'),
          ('08-leaderboard', 'Рейтинг', 'Leaderboard'),
          ('09-wallet-after-payout', 'Кошелёк после выплаты', 'Wallet after the payout')]
SLOGANS = ['Пиздеть — не мешки ворочать. Но теперь платно.', 'Не согласен? Создавай рынок.',
           'Каждый дейлик — инвестиционная возможность.', 'Коллективный разум. Коллективная подлива.',
           'Экономика настоящая. Ценность сомнительная.', 'Твой прогноз. Твои койны. Твои проблемы.']
LOGO = '<svg width="40" height="40" viewBox="0 0 32 32" aria-hidden="true"><path d="M4 6a3 3 0 0 1 3-3h18a3 3 0 0 1 3 3v14a3 3 0 0 1-3 3H14l-6 6v-6H7a3 3 0 0 1-3-3z" fill="#fff" stroke="#141417" stroke-width="2"/><path d="M6 5h11L9 21H7a1 1 0 0 1-1-1z" fill="#0a7360"/><path d="M19 5h6a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H11z" fill="#b93d22"/></svg>'


def fig(src, cap, cls=''):
    return f'<figure class="{cls}"><img loading="lazy" src="{src}" alt="{html.escape(cap)}"><figcaption>{html.escape(cap)}</figcaption></figure>'


def screens(lang, dev):
    width = 1440 if dev == 'desktop' else 780
    i = 1 if lang == 'ru' else 2
    figs = ''.join(fig(img(f'screens/{lang}/{dev}/{f}.png', width), f'{n + 1}. {s[i]}' if n < 8 else f'+ {s[i]}')
                   for n, s in enumerate(SCENES) for f in [s[0]])
    return f'<div class="grid {"desk" if dev == "desktop" else "mob"}">{figs}</div>'


body = f'''
<header>
  <div class="brand">{LOGO}<span>YapBet</span></div>
  <p class="lead">Тизер на основе интерактивного прототипа (YapChain-first). Все кадры продукта — настоящий рендер прототипа в Chromium.
  Люди, сообщество «Подливычи» и транзакции вымышлены; все движения YAP — симуляция (фиктивные идентификаторы тестовой сети, в YapChain ничего не отправляется).
  Мемный контент — только для тизера и не меняет политику рынков. Упоминания Claude — шутки; связи с Anthropic или одобрения с её стороны нет.</p>
  <span class="chip">Прототип · симуляция YAP тестовой сети · денег не стоят</span>
  <nav>
    <a href="#video">Видео</a><a href="#covers">Обложки</a><a href="#slogans">Слоганы</a><a href="#ru-desk">RU · десктоп</a>
    <a href="#ru-mob">RU · мобильный</a><a href="#en-desk">EN · desktop</a><a href="#en-mob">EN · mobile</a>
  </nav>
</header>
<section id="video"><h2>Промо-ролик</h2>
<div class="grid two">
  <figure><video src="{video('yapbet-teaser-ru.mp4')}" autoplay loop muted playsinline controls></video><figcaption>RU · «Зарабатывай на чужих проёбах.»</figcaption></figure>
  <figure><video src="{video('yapbet-teaser-en.mp4')}" autoplay loop muted playsinline controls></video><figcaption>EN · “Put your YAP where your mouth is.”</figcaption></figure>
</div>
<p class="note">Сценарий: лента «Подливычей» → «Оподливимся ли в спринте №42?» → 10 YAP на «Да» → квитанция → демо-время: конец спринта, Иван Петрович подводит итог «Да» →
выплата 15 YAP → баланс 420,69 → 425,69 YAP. В README идёт GIF (те же кадры, 960 px).</p></section>
<section id="covers"><h2>Обложки</h2><div class="grid one">
{fig(img('covers/cover-ru-main.png', 2560, 90), 'cover-ru-main — «Зарабатывай на чужих проёбах.»')}
{fig(img('covers/cover-en-main.png', 2560, 90), 'cover-en-main — “Put your YAP where your mouth is.”')}
{fig(img('covers/cover-ru-daily.png', 2560, 90), 'cover-ru-daily — «Каждый дейлик — инвестиционная возможность.»')}
</div>
<div class="grid two">{fig(img('endcard-ru.png'), 'Финальный кадр RU')}{fig(img('endcard-en.png'), 'Final frame EN')}</div></section>
<section id="slogans"><h2>Слоганы</h2><div class="grid three">
{''.join(fig(img(f'slogans/slogan-{i}.png', 1080, 90), s) for i, s in enumerate(SLOGANS, 1))}
</div></section>
<section id="ru-desk"><h2>Скриншоты · RU · десктоп</h2>{screens('ru', 'desktop')}</section>
<section id="ru-mob"><h2>Скриншоты · RU · мобильный</h2>{screens('ru', 'mobile')}</section>
<section id="en-desk"><h2>Screenshots · EN · desktop</h2>{screens('en', 'desktop')}</section>
<section id="en-mob"><h2>Screenshots · EN · mobile</h2>{screens('en', 'mobile')}</section>
<div id="lb" hidden><img alt=""></div>
'''

page = f'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>YapBet Teaser</title>
<style>
{FONTS}
:root {{ --bg:#f4f4f2; --card:#fff; --ink:#141417; --ink-2:#3d3e46; --muted:#595b64; --rule:#e1e1de; --marker:#ffd84a; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:400 16px/1.5 'IBM Plex Sans',sans-serif; }}
header, section {{ max-width:1600px; margin:0 auto; padding:0 32px; }}
header {{ padding-top:40px; }}
.brand {{ display:flex; align-items:center; gap:12px; font:700 40px 'IBM Plex Serif',serif; }}
.lead {{ color:var(--ink-2); max-width:1000px; }}
.chip {{ display:inline-block; border:1px dashed #c6c6c2; border-radius:6px; padding:4px 10px; font:600 13px 'IBM Plex Sans',sans-serif; color:var(--muted); }}
nav {{ position:sticky; top:0; z-index:5; display:flex; flex-wrap:wrap; gap:6px 18px; padding:12px 0; margin-top:16px; background:var(--bg); border-bottom:1px solid var(--rule); }}
nav a {{ color:var(--ink); font-weight:600; text-decoration:none; }}
nav a:hover {{ text-decoration:underline; }}
h2 {{ font:700 28px 'IBM Plex Serif',serif; margin:48px 0 16px; scroll-margin-top:60px; }}
.grid {{ display:grid; gap:24px; margin-bottom:24px; }}
.one {{ grid-template-columns:1fr; }} .two {{ grid-template-columns:repeat(2,1fr); }} .three {{ grid-template-columns:repeat(3,1fr); }}
.desk {{ grid-template-columns:repeat(2,1fr); }} .mob {{ grid-template-columns:repeat(5,1fr); }}
figure {{ margin:0; }}
figure img, figure video {{ display:block; width:100%; border:1px solid var(--rule); border-radius:10px; background:#fff; }}
figure img {{ cursor:zoom-in; }}
figcaption {{ font:600 14px 'IBM Plex Sans',sans-serif; color:var(--ink-2); margin-top:6px; }}
.note {{ color:var(--muted); max-width:1000px; }}
#lb {{ position:fixed; inset:0; z-index:10; background:rgb(20 20 23 / .86); display:grid; place-items:center; padding:24px; cursor:zoom-out; }}
#lb[hidden] {{ display:none; }}
#lb img {{ max-width:100%; max-height:100%; border-radius:8px; }}
@media (max-width:900px) {{ .two,.three,.desk {{ grid-template-columns:1fr; }} .mob {{ grid-template-columns:repeat(2,1fr); }} header,section {{ padding:0 16px; }} }}
</style></head><body>
{body}
<footer style="max-width:1600px;margin:40px auto 60px;padding:0 32px" class="note">YapBet · teaser draft for owner review · originals in docs/media/teaser/</footer>
<script>
const lb = document.getElementById('lb'), li = lb.querySelector('img');
document.addEventListener('click', (e) => {{
  const t = e.target;
  if (t instanceof HTMLImageElement && t.closest('figure')) {{ li.src = t.src; lb.hidden = false; }}
  else if (t === lb || t === li) lb.hidden = true;
}});
document.addEventListener('keydown', (e) => {{ if (e.key === 'Escape') lb.hidden = true; }});
</script>
</body></html>'''
out = ROOT / 'teaser-review.html'
out.write_text(page)
print(f'{out.name}: {out.stat().st_size / 1e6:.1f} MB')
