"""README 첫 화면 배너를 만든다 — 실뭉치를 굴리는 픽셀 고양이와 노트 그래프.

    python .github/readme-banner/build.py            # public-docs/assets/readme/hero.*.svg 를 다시 쓴다
    python .github/readme-banner/build.py --check    # 지금 파일과 같은지만 본다 (다르면 종료코드 1)
    python .github/readme-banner/build.py --add-text "새 문구" --font galmuri

문구를 바꾸거나 언어를 더할 때는 `--add-text`로 글자 모양을 `art.json`에 넣고 아래 `TEXT`를 고친다.
`--add-text`에만 playwright와 Chrome이 필요하다. 글꼴은 Galmuri11(한글·라틴)과 Fusion Pixel 12px(중국어
간체)이며 둘 다 SIL OFL이다. SVG에는 글꼴이 아니라 칠한 칸만 들어간다.

좌표 단위는 칸이고 한 칸은 4px이다. 고양이·실뭉치·글자는 칸으로 그리고(crispEdges), 그래프만 매끈한
벡터로 그린다. `art.json`의 `graph`는 노드 [x, y, 반지름, 색 묶음]과 링크 [노드, 노드]다.
"""
import argparse
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ART = HERE / "art.json"
OUT = HERE.parents[1] / "public-docs" / "assets" / "readme"

CELL = 4                     # 한 칸의 픽셀
W, H, FLOOR = 320, 100, 85   # 칸 단위 크기와 바닥 높이
TURN = 4.8                   # 고양이가 한 번 굴리는 시간(초). 그래프의 불빛은 두 번에 한 번 번진다
TICKS = 240                  # 한 바퀴를 나눈 눈금
PINK_BALL = (231, FLOOR - 4, 10)    # 실뭉치가 쉬는 자리의 (중심 x, 중심 y, 반지름)
MINT_BALL = (191, FLOOR - 1, 6.5)
EDGE = 1.3                   # 실뭉치 윤곽선의 두께
PUSH = 14                    # 민트 실뭉치가 밀려나는 칸 수

TITLE = "osk-system"
# 언어: 제목의 (x, 기준선, 배율)과 문구별 (글, x, 기준선, 배율)
TEXT = {
    "en": ((12, 36, 1.75), [("Let your sessions", 12.6, 53, .875), ("grow into knowledge.", 12.6, 66.5, .875)]),
    "ko": ((12, 36, 1.75), [("쌓이는 세션이", 12.6, 53, .875), ("지식이 되도록.", 12.6, 66.5, .875)]),
    "zh-CN": ((12, 41, 1.75), [("让对话沉淀为知识。", 12.4, 61.5, 1.25)]),
}
THEMES = {
    "dark": dict(wall="#2b2452", floor="#221b45", shadow="#1a1436", title="#ffffff", tagline="#c3bbec",
                 link="#a79ee0", spaces=("#a98bff", "#4fd18a", "#f5bd4f"), glow="#ffffff",
                 rim="#7a6fbe", shine="#322c4a", ear="#7a4668", whisker="#9d94cc", lid="#8d84b8", yarn_edge="#171231"),
    "light": dict(wall="#ffe8c2", floor="#f7d49c", shadow="#e3b877", title="#2a1c2e", tagline="#7a5a48",
                  link="#8a6a44", spaces=("#7c4ddb", "#2f9e5b", "#e0920a"), glow="#e8450c",
                  rim=None, shine="#3b3546", ear="#6b3f55", whisker="#6a5f78", lid="#a89bb0", yarn_edge="#4a2c2a"),
}
FUR = "#17141f"
PINK = ("#ffd6e8", "#ff8fbe", "#dd5594", "#8a2f6d")
MINT = ("#d2fff0", "#7fe3c4", "#35ad92", "#1d6a66")
FONTS = {
    "galmuri": ("Galmuri11", 400, "https://cdn.jsdelivr.net/npm/galmuri@2.39.2/dist/galmuri.css"),
    "galmuri-bold": ("Galmuri11", 700, "https://cdn.jsdelivr.net/npm/galmuri@2.39.2/dist/galmuri.css"),
    "fusion-sc": ("Fusion Pixel 12px Proportional SC", 400,
                  "https://cdn.jsdelivr.net/npm/@fontsource/fusion-pixel-12px-proportional-sc/index.css"),
}


# ── 칸으로 그리는 도구 ──────────────────────────────────────
def runs(cells):
    """칸 묶음을 가로로 이어 붙인 path로 바꾼다."""
    rows = {}
    for x, y in cells:
        rows.setdefault(y, set()).add(x)
    d = ""
    for y in sorted(rows):
        start = prev = None
        for x in sorted(rows[y]) + [None]:
            if prev is not None and x == prev + 1:
                prev = x
                continue
            if prev is not None:
                d += f"M{start} {y}h{prev - start + 1}v1h-{prev - start + 1}z"
            start = prev = x
    return d


def fill(cells, color):
    return f'<path fill="{color}" d="{runs(cells)}"/>'


def paint(pixels):
    """{칸: 색}을 색마다 path 하나로 모은다."""
    by_color = {}
    for x, y in sorted(pixels, key=lambda c: (c[1], c[0])):
        if 0 <= x < W and 0 <= y < H:
            by_color.setdefault(pixels[x, y], []).append((x, y))
    return "".join(fill(cells, color) for color, cells in by_color.items())


def rect(x, y, w, h):
    return [(x + i, y + j) for j in range(h) for i in range(w)]


def ellipse(cx, cy, rx, ry):
    return {(x, y) for x in range(int(cx - rx) - 1, int(cx + rx) + 2)
            for y in range(int(cy - ry) - 1, int(cy + ry) + 2)
            if ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1}


def segment(a, b):
    (x, y), (x1, y1) = [(round(p[0]), round(p[1])) for p in (a, b)]
    dx, dy = abs(x1 - x), -abs(y1 - y)
    sx, sy, err, out = (1 if x < x1 else -1), (1 if y < y1 else -1), dx + dy, []
    while True:
        out.append((x, y))
        if (x, y) == (x1, y1):
            return out
        twice = 2 * err
        if twice >= dy:
            err += dy
            x += sx
        if twice <= dx:
            err += dx
            y += sy


def limb(points, width):
    return {c for a, b in zip(points, points[1:]) for x, y in segment(a, b) for c in ellipse(x, y, width, width)}


def beside(cells):
    return {(x + i, y + j) for x, y in cells for i, j in ((1, 0), (-1, 0), (0, 1), (0, -1))}


def tidy(cells):
    """윤곽에서 한 칸짜리 돌기를 없앤다."""
    for _ in range(2):
        cells = {c for c in cells if len(beside([c]) & cells) > 1}
    return cells


# ── 움직임 ─────────────────────────────────────────────────
def pink_offset(t):
    """분홍 실뭉치가 굴러간 칸 수. t는 한 바퀴의 0~1."""
    if t < .10 or t > .92:
        return 0
    u = (t - .10) / .38 if t < .48 else (.92 - t) / .44
    return round(28 * (1 - (1 - max(0, min(1, u))) ** 2.2))


def touch():
    """분홍이 굴러가 민트와 윤곽이 맞닿는 시각."""
    (px, py, pr), (mx, my, mr) = PINK_BALL, MINT_BALL
    gap = px - mx - math.sqrt((pr + mr + 2 * EDGE) ** 2 - (py - my) ** 2)
    return next(i / TICKS for i in range(TICKS) if pink_offset(i / TICKS) >= int(gap))


TOUCH = touch()


def mint_offset(t):
    """민트 실뭉치는 분홍이 닿으면 그보다 조금 빠르게 밀려나 서서히 멈추고, 천천히 굴러 돌아온다."""
    if t < .60:
        return round(PUSH * (1 - (1 - max(0, min(1, (t - TOUCH) / .30))) ** 2))
    return round(PUSH * (1 + math.cos(math.pi * min(1, (t - .60) / .34))) / 2)


class Banner:
    def __init__(self, theme):
        self.color, self.layers, self.css = THEMES[theme], [], ""

    def track(self, name, value):
        """시각마다의 값을 끊어 움직이는 keyframes로 적는다."""
        frames, last = "", None
        for i in range(TICKS + 1):
            now = value(i / TICKS)
            if now != last:
                frames += f"{i / TICKS * 100:.1f}%{{{now}}}"
                last = now
        self.css += f"@keyframes {name}{{{frames}}}.{name}{{animation:{name} {TURN}s step-end infinite}}"

    def show(self, name, when):
        self.track(name, lambda t: f"opacity:{1 if when(t) else 0}")

    def group(self, name, body, first=True):
        hidden = "" if first else ' opacity="0"'
        self.layers.append(f'<g class="m {name}"{hidden}>{body}</g>')

    # ── 배경과 글자 ──
    def backdrop(self):
        c = self.color
        pixels = dict.fromkeys(rect(0, 0, W, H), c["wall"])
        pixels.update(dict.fromkeys(rect(0, FLOOR, W, H - FLOOR), c["floor"]))
        pixels.update(dict.fromkeys([(x, FLOOR - 1) for x in range(0, W, 2)], c["floor"]))
        return paint(pixels)

    def words(self, glyphs, lang):
        (x, y, k), lines = TEXT[lang]
        todo = [(TITLE, x, y, k, self.color["title"])] + [(*line, self.color["tagline"]) for line in lines]
        body = ""
        for text, x, y, k, color in todo:
            g = glyphs[text]
            cells = [(g["x"] + i, g["y"] + j) for j, row in enumerate(g["rows"]) for i, ch in enumerate(row) if ch == "#"]
            body += f'<path transform="translate({x} {y}) scale({k})" fill="{color}" d="{runs(cells)}"/>'
        self.layers.append(body)

    # ── 그래프 ──
    def graph(self, nodes, links):
        c = self.color
        num = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
        at = lambda i: f"{num(nodes[i][0])} {num(nodes[i][1])}"
        dot = lambda i, grow="": f'cx="{num(nodes[i][0])}" cy="{num(nodes[i][1])}" r="{nodes[i][2] + (grow or 0)}"'
        lines = f'<path fill="none" stroke="{c["link"]}" stroke-opacity="0.42" stroke-width=".42" d="' \
            + "".join(f"M{at(a)}L{at(b)}" for a, b in links) + '"/>'
        dots = "".join(f'<circle {dot(i)} fill="{c["spaces"][n[3]]}"/>' for i, n in enumerate(nodes))
        # 근거가 바뀌면 재검토가 번지듯, 노트 하나에서 이어진 노트로 불이 옮겨 간다
        near = {}
        for a, b in links:
            near.setdefault(a, []).append(b)
            near.setdefault(b, []).append(a)
        begin = min((i for i, n in enumerate(nodes) if n[2] < 2), key=lambda i: nodes[i][0] * .5 - nodes[i][1])
        lit = lambda i, t: f'<circle class="m n" style="animation-delay:{t:.2f}s" {dot(i, .35)}/>'
        seen, queue, lit_lines, lit_dots = {begin}, [(begin, TURN * .46, 0)], "", lit(begin, TURN * .46)
        while queue:
            a, t, depth = queue.pop(0)
            if depth >= 3:
                continue
            for b in sorted(near[a], key=lambda i: -nodes[i][2])[:99 if depth < 2 else 6]:
                if b in seen:
                    continue
                seen.add(b)
                arrive = t + (.18 + math.dist(nodes[a][:2], nodes[b][:2]) * .012)
                lit_lines += f'<path class="m e" style="animation-delay:{t:.2f}s" pathLength="1" d="M{at(a)}L{at(b)}"/>'
                lit_dots += lit(b, arrive)
                queue.append((b, arrive + .05, depth + 1))
        self.layers.append(
            f'<g class="m sway" shape-rendering="geometricPrecision">{lines}<g fill="none" stroke="{c["glow"]}" '
            f'stroke-width=".55">{lit_lines}</g>{dots}<g fill="{c["glow"]}">{lit_dots}</g></g>')
        self.css += (
            f".e{{opacity:0;stroke-dasharray:1;stroke-dashoffset:1;animation:e {TURN * 2}s infinite}}"
            "@keyframes e{0%{opacity:1;stroke-dashoffset:1}4%,18%{opacity:1;stroke-dashoffset:0}28%,100%{opacity:0;stroke-dashoffset:0}}"
            f".n{{opacity:0;animation:n {TURN * 2}s infinite}}@keyframes n{{0%{{opacity:0}}2.5%,16%{{opacity:1}}28%,100%{{opacity:0}}}}"
            ".sway{transform-origin:225px 34px;animation:sway 13s ease-in-out infinite alternate}"
            "@keyframes sway{from{transform:rotate(-1.1deg) translateY(-.5px)}to{transform:rotate(1.1deg) translateY(.5px)}}")

    # ── 실뭉치 ──
    def ball(self, move, frame, cx, cy, r, palette, offset, turned, under):
        """무늬를 조금씩 돌린 그림을 굴러간 거리에 맞춰 바꿔 보인다."""
        step = 2 * math.pi / 16
        self.layers.append(f'<g class="m {move}">{under}')
        for k in range(round(max(offset(i / TICKS) for i in range(TICKS)) / (r * step)) + 1):
            self.show(f"{frame}{k}", lambda t, k=k: round(offset(t) / (r * step)) == k)
            self.group(f"{frame}{k}", self.yarn(cx, cy, r, palette, turned - k * step), k == 0)
        self.layers.append("</g>")

    def yarn(self, cx, cy, r, palette, angle):
        by_color, reach = {}, int(r) + 2
        for dy in range(-reach, reach + 1):
            for dx in range(-reach, reach + 1):
                far = math.hypot(dx, dy)
                if far > r + EDGE:
                    continue
                color = self.color["yarn_edge"]
                if far <= r + .3:
                    u = dx * math.cos(-angle) - dy * math.sin(-angle)
                    v = dx * math.sin(-angle) + dy * math.cos(-angle)
                    if u * .8 - v * .6 > r * .15:
                        wind = math.hypot(u + r * 1.1, v + r * .5)
                    elif v > r * .1:
                        wind = math.hypot(u - r * .9, v + r * 1.1)
                    else:
                        wind = math.hypot(u - r * .3, v - r * 1.3)
                    shade = (dx * .6 + dy * .8) / r
                    color = palette[min(3, (0 if shade < -.55 else 1 if shade < .25 else 2) + int(wind / 1.7) % 2)]
                by_color.setdefault(color, []).append((cx + dx, cy + dy))
        return "".join(fill(cells, color) for color, cells in by_color.items())

    def balls(self):
        (px, py, pr), (mx, my, mr) = PINK_BALL, MINT_BALL
        shadow = lambda x, w: f'<path fill="{self.color["shadow"]}" d="M{x - w} {FLOOR + 6}h{2 * w + 1}v2h-{2 * w + 1}z"/>'
        self.track("rl", lambda t: f"transform:translate({-pink_offset(t)}px,0)")
        self.track("r2", lambda t: f"transform:translate({-mint_offset(t)}px,0)")
        self.track("tx", lambda t: f"transform:scaleX({-pink_offset(t)})")
        # 민트 실은 바닥에 그대로 있고, 실뭉치가 그 위로 굴러 가면 감기고 돌아오면 풀린다
        slack, lie = PUSH + 6, mx - PUSH - 6
        self.track("ty", lambda t: f"transform:scaleX({1 - mint_offset(t) / slack:.4g})")
        self.css += f".tx{{transform-origin:{px}px 0}}.ty{{transform-origin:{lie}px 0}}"
        tail = [(x, FLOOR + 6 + round(1.3 * math.sin((x - lie) * .42))) for x in range(lie - 15, lie)]
        self.layers.append(fill(tail, MINT[1]) + f'<rect class="m ty" x="{lie}" y="{FLOOR + 6}" width="{slack}" height="1" '
                           f'fill="{MINT[1]}"/>')
        self.ball("r2", "z", mx, my, mr, MINT, mint_offset, .6, shadow(mx, 6))
        # 분홍 실은 구른 만큼 바닥에 풀린다
        trail = [(x, FLOOR + 6 + round(1.2 * math.sin((x - px) * .34))) for x in range(px, px + 24)]
        self.layers.append(fill(trail, PINK[1]) + f'<rect class="m tx" x="{px}" y="{FLOOR + 6}" width="1" height="1" '
                           f'fill="{PINK[1]}" transform="scale(0 1)"/>')
        self.ball("rl", "y", px, py, pr, PINK, pink_offset, 0, shadow(px, 8))

    # ── 고양이 ──
    def cat(self):
        """몸은 그대로 두고 앞발·꼬리·눈꺼풀만 바꿔 보인다. 반환값은 실뭉치 위에 올릴 부분을 그리는 함수."""
        c, k = self.color, .79
        X, Y = (lambda x: 280 + (x - 276) * k), (lambda y: FLOOR + 4 + (y - 132) * k)
        blob = lambda cx, cy, rx, ry: ellipse(X(cx), Y(cy), rx * k, ry * k)
        bone = lambda points, width: limb([(X(x), Y(y)) for x, y in points], width * k)
        left, right, top = round(X(245)), round(X(270.5)), round(Y(56))
        tall = round(Y(68)) - top
        ears = {(x, top + i) for i in range(tall) for x in range(left + i // 3, left + i // 3 + i + 1)} \
            | {(x, top + i) for i in range(tall) for x in range(right - i // 3 - i, right - i // 3 + 1)}
        body = tidy(blob(276, 112, 19, 20) | blob(270, 96, 13, 15) | blob(284, 119, 18, 11) | blob(258, 76, 15, 12.5) | ears
                    | bone([(264, 112), (258, 126)], 4) | bone([(280, 121), (262, 126)], 3.6))
        pixels = dict.fromkeys([(x + i, FLOOR + 4 + j) for x in range(int(X(256)), int(X(303))) for i in (0, 1) for j in (0, 1)],
                               c["shadow"])
        pixels.update(dict.fromkeys(body, FUR))
        if c["rim"]:
            pixels.update(dict.fromkeys(beside(body) - body, c["rim"]))
        for x, y in blob(272, 104, 10, 14):
            if ((x - X(272)) / (10 * k)) ** 2 + ((y - Y(104)) / (14 * k)) ** 2 > .68 and x > X(276) and y < Y(108):
                pixels[x, y] = c["shine"]
        for i in range(3, tall - 1):
            for x in range(max(1, i - 3)):
                pixels[left + i // 3 + 1 + x, top + i] = pixels[right - i // 3 - 1 - x, top + i] = c["ear"]
        eye_y, eyes = round(Y(76)), [round(X(252)), round(X(265))]
        for ex in eyes:
            for dy, reach in zip(range(-2, 3), (1, 2, 2, 2, 1)):
                pixels.update(dict.fromkeys(rect(ex - reach, eye_y + dy, reach * 2 + 1, 1), "#ffd84a"))
            pixels.update(dict.fromkeys(rect(ex - 1, eye_y - 1, 2, 3), FUR))
            pixels[ex - 1, eye_y - 2] = "#fff7cf"
        pixels.update(dict.fromkeys(rect(round(X(258)), eye_y + 4, 2, 1), "#ff8fbe"))
        for i in range(5):
            for x in (eyes[0] - 8 - i, eyes[1] + 5 + i):
                pixels[x, eye_y + 3 - i // 4] = pixels[x, eye_y + 5] = c["whisker"]
        self.layers.append(f"<g>{paint(pixels)}</g>")

        def part(name, cells, first):
            rim = fill(beside(cells) - cells - body, c["rim"]) if c["rim"] else ""
            self.group(name, rim + fill(cells, FUR), first)

        def moving():
            self.show("p0", lambda t: t < .13 or t > .90)       # 실뭉치 위에 얹은 앞발
            self.show("p1", lambda t: .74 <= t <= .90)          # 돌아오는 실뭉치를 기다리며 든 앞발
            self.show("p2", lambda t: .13 <= t < .74)           # 치고 내린 앞발
            for i, reach in enumerate((((248, 102), (236, 103), (225, 106)), ((247, 98), (236, 91), (229, 84)),
                                       ((249, 101), (240, 106), (236, 113)))):
                part(f"p{i}", tidy(bone([(262, 100), *reach], 3.5)), i == 0)
            for i, (swing, beats) in enumerate(((-1, (0,)), (0, (1, 3)), (1, (2,)))):
                tail = [(292 + (15 + swing * 3) * math.sin(j / 40 * 2.6) + swing * 4 * (j / 40) ** 2,
                         122 - 46 * j / 40 + 3 * math.sin(j / 40 * 6)) for j in range(41)]
                self.show(f"t{i}", lambda t, beats=beats: int(t * 8) % 4 in beats)
                part(f"t{i}", tidy(bone(tail, 2.9)), i == 1)
            self.show("bk", lambda t: .60 < t < .635)
            for cells, color in (({(ex + i, eye_y + j) for ex in eyes for i in range(-2, 3) for j in range(-2, 3)}, FUR),
                                 ({(ex + i, eye_y + (abs(i) < 2)) for ex in eyes for i in range(-2, 3)}, c["lid"])):
                self.layers.append(f'<path class="m bk" style="opacity:0" fill="{color}" d="{runs(cells)}"/>')
        return moving


def build(lang, theme, art):
    b = Banner(theme)
    base = b.backdrop()
    b.words(art["glyphs"], lang)
    b.graph(art["graph"]["nodes"], art["graph"]["links"])
    moving = b.cat()
    b.balls()
    moving()
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W * CELL}" height="{H * CELL}" viewBox="0 0 {W} {H}" role="img" '
        'aria-labelledby="t d"><title id="t">osk-system</title><desc id="d">A black pixel cat bats a ball of yarn across the '
        f'floor, beside a smooth graph of linked notes.</desc><style>{b.css}@media(prefers-reduced-motion:reduce)'
        f'{{.s,.m{{animation:none!important}}}}</style><clipPath id="c"><rect width="{W}" height="{H}" rx="5"/></clipPath>'
        f'<g clip-path="url(#c)" shape-rendering="crispEdges">{base}{"".join(b.layers)}</g></svg>\n')


def add_text(text, font, art):
    """글꼴로 글자를 한 번 그려 칠해진 칸만 `art.json`에 남긴다."""
    from playwright.sync_api import sync_playwright
    family, weight, css = FONTS[font]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_content(f'<link rel=stylesheet href="{css}">')
        loaded, cells = page.evaluate("""async ([family, weight, text]) => {
            const font = `${weight} 12px "${family}"`, c = document.createElement('canvas'), out = [];
            const faces = await document.fonts.load(font, text);
            c.width = 600; c.height = 20;
            const x = c.getContext('2d'); x.font = font; x.fillText(text, 2, 14);
            const d = x.getImageData(0, 0, 600, 20).data;
            for (let i = 0; i < 12000; i++) if (d[i * 4 + 3] > 110) out.push([i % 600 - 2, Math.floor(i / 600) - 14]);
            return [faces.length, out];
        }""", [family, weight, text])
        browser.close()
    if not loaded or not cells:
        sys.exit(f"글꼴을 불러오지 못했다: {family}")
    x0, y0 = min(x for x, _ in cells), min(y for _, y in cells)
    on = {(x, y) for x, y in cells}
    art["glyphs"][text] = {"font": font, "x": x0, "y": y0, "rows": [
        "".join("#" if (x, y) in on else "." for x in range(x0, max(q for q, _ in cells) + 1))
        for y in range(y0, max(q for _, q in cells) + 1)]}
    # 좌표 묶음은 한 줄에 둔다 — 문구를 더해도 diff에 그 문구만 보이도록
    data = re.sub(r"\[\s+([-\d.,\s]+?)\s+\]", lambda m: "[" + re.sub(r"\s+", " ", m[1]) + "]",
                  json.dumps(art, ensure_ascii=False, indent=1))
    ART.write_text(data + "\n", encoding="utf-8", newline="\n")
    print("\n".join(art["glyphs"][text]["rows"]))


def main():
    ap = argparse.ArgumentParser(description="README 배너를 만든다")
    ap.add_argument("--check", action="store_true", help="쓰지 않고 지금 파일과 견준다")
    ap.add_argument("--add-text", metavar="글", help="글자 모양을 art.json에 넣는다")
    ap.add_argument("--font", choices=FONTS, default="galmuri")
    args = ap.parse_args()
    art = json.loads(ART.read_text(encoding="utf-8"))
    if args.add_text:
        return add_text(args.add_text, args.font, art)
    stale = []
    for lang in TEXT:
        for theme in THEMES:
            path, svg = OUT / f"hero.{lang}.{theme}.svg", build(lang, theme, art).encode("utf-8")
            if args.check:
                if not path.exists() or path.read_bytes() != svg:
                    stale.append(path.name)
            else:
                path.write_bytes(svg)
                print(path.name, f"{len(svg) // 1024} KB")
    if stale:
        sys.exit("다시 만들어야 한다: " + ", ".join(stale))


if __name__ == "__main__":
    main()
