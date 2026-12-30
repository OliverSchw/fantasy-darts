"""Zeichnet das Kartenblatt für Doppelkopf (24 Karten + Rückseite) als ein SVG-Raster 5 x 5. Alles selbst gezeichnet.

Aufruf: python scripts/make_cards.py /pfad/zu/LiberationSerif-Bold.ttf > cards.svg  (braucht fonttools)
Das SVG danach in 1500 x 2250 als app/static/cards.webp speichern (Browser-Screenshot mit transparentem Hintergrund) und
die Versionsnummer ?v=... in app.css erhöhen. Reihenfolge der Felder: Kreuz, Pik, Herz, Karo mit je A 10 K D B 9, dann
die Rückseite - doko.js (face) rechnet damit.
"""
import sys
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

W, H = 200, 300
SUITS, RANKS = "CSHD", "ATKQJ9"
RED, BLACK, INK, GOLD = "#c8141e", "#17181c", "#2b2018", "#e9b53a"
PIP = {  # in einem Kasten von -50 bis 50
    "H": "M0 46C-14 28-47 8-47-18C-47-36-34-46-22-46C-11-46-3-39 0-29C3-39 11-46 22-46C34-46 47-36 47-18C47 8 14 28 0 46Z",
    "D": "M0-50C10-30 24-12 38 0C24 12 10 30 0 50C-10 30-24 12-38 0C-24-12-10-30 0-50Z",
    "S": "M0-48C14-28 46-10 46 14C46 29 35 37 24 37C15 37 8 33 4 26C5 37 9 44 17 49H-17C-9 44-5 37-4 26C-8 33-15 37-24 37C-35 37-46 29-46 14C-46-10-14-28 0-48Z",
    "C": "M0-48C13-48 23-38 23-26C23-19 20-13 15-9C19-11 23-12 27-12C39-12 48-3 48 9C48 21 39 30 27 30C17 30 8 24 4 15C5 32 9 42 17 49H-17C-9 42-5 32-4 15C-8 24-17 30-27 30C-39 30-48 21-48 9C-48-3-39-12-27-12C-23-12-19-11-15-9C-20-13-23-19-23-26C-23-38-13-48 0-48Z",
}
LOOK = {  # Gewand, Zweitfarbe, Haare (K, D, B), Hintergrund
    "C": ("#1f7a55", "#f0d58a", ("#6b4a2b", "#3a2417", "#7a4a22"), "#eef6ea"),
    "S": ("#2a4a9c", "#bcd3f5", ("#8d9097", "#17141a", "#2a2020"), "#e9f0fb"),
    "H": ("#b71f2d", "#f7d774", ("#c98a3a", "#e3b04b", "#d29a45"), "#fdf0e6"),
    "D": ("#d8701c", "#5a2f86", ("#ece6da", "#a3431c", "#a8551f"), "#fff5e0"),
}
font = TTFont(sys.argv[1])
glyphs, cmap = font.getGlyphSet(), font.getBestCmap()
cap = getattr(font["OS/2"], "sCapHeight", 0) or round(font["head"].unitsPerEm * 0.66)


def text(s, x, y, h, fill, squeeze=1.0, gap=0):
    """Schrift als Pfad: linke Kante x, Oberkante y, Versalhöhe h."""
    k, out, pos = h / cap, "", 0
    for ch in s:
        g = glyphs[cmap[ord(ch)]]
        pen = SVGPathPen(glyphs)
        g.draw(pen)
        out += f'<path transform="translate({pos} 0)" d="{pen.getCommands()}"/>'
        pos += g.width + gap
    return f'<g fill="{fill}" transform="translate({x - pos * k * squeeze / 2:.2f} {y + h}) scale({k * squeeze:.5f} {-k:.5f})">{out}</g>'


def pip(s, x, y, size, fill=None, flip=False, extra=""):
    c = fill or (RED if s in "HD" else BLACK)
    return f'<path d="{PIP[s]}" fill="{c}" {extra} transform="translate({x} {y}) rotate({180 if flip else 0}) scale({size / 100})"/>'


def face(skin, lips, brow, lash=False):
    eyes = "".join(f'<ellipse cx="{x}" cy="75" rx="3.4" ry="{2.7 if lash else 2.2}" fill="#fff" stroke="none"/><circle cx="{x + .3}" cy="75.2" r="1.7" fill="{INK}" stroke="none"/>'
                   f'<path d="M{x - 4.4} {74.2 if lash else 73.6}q4.4-3.8 8.8 0" fill="none" stroke-width="{1.7 if lash else 1.2}"/>'
                   f'<path d="M{x - 5} {68 if lash else 68.5}q5-{4 if lash else 2.6} 10 0" fill="none" stroke="{brow}" stroke-width="{1.4 if lash else 2.4}"/>' for x in (92, 108))
    return (f'<path d="M83 70C83 58 90 52 100 52C110 52 117 58 117 70C117 86 109 99 100 99C91 99 83 86 83 70Z" fill="{skin}"/>'
            f'<circle cx="88.5" cy="83" r="3.6" fill="#e8806a" opacity=".45" stroke="none"/><circle cx="111.5" cy="83" r="3.6" fill="#e8806a" opacity=".45" stroke="none"/>{eyes}'
            f'<path d="M100 76l-2.6 8.2q2.6 1.8 5 0" fill="none" stroke-width="1.2"/><path d="M95 90.4q5 3.4 10 0q-5-2.6-10 0Z" fill="{lips}" stroke-width=".7"/>')


def king(s, robe, second, hair):
    specks = "".join(f'<path d="M{x} {y}l-1.6 4.4h3.2Z" fill="{INK}" stroke="none"/>' for x, y in ((74, 119), (84, 127), (100, 131), (116, 127), (126, 119)))
    return f'''<path d="M50 150V132C56 114 72 107 86 104H114C128 107 144 114 150 132V150Z" fill="{robe}"/>
<path d="M58 150V126M142 150V126" stroke="{GOLD}" stroke-width="3"/>
<path d="M88 150L100 126L112 150Z" fill="{second}"/>
<path d="M76 64C68 84 70 104 79 113C84 108 85 96 85 82H115C115 96 116 108 121 113C130 104 132 84 124 64Z" fill="{hair}"/>
{face("#f6d2b0", "#b8483c", hair)}
<path d="M83 79C80 104 90 121 100 124C110 121 120 104 117 79C115 86 109 87 100 86.500C91 87 85 86 83 79Z" fill="{hair}"/>
<path d="M95 91.500q5 3 10 0" fill="none" stroke="#b8483c" stroke-width="2.200"/>
<path d="M92 100q2 10 6 15M108 100q-2 10-6 15M100 100v16" fill="none" stroke-width=".8" opacity=".6"/>
<path d="M70 108C82 124 118 124 130 108L139 119C122 143 78 143 61 119Z" fill="#fffdf6"/>{specks}
<path d="M77 60L71 33L86 45L100 25L114 45L129 33L123 60Z" fill="{GOLD}"/><path d="M80 57L78 43L88 50L100 35L112 50L122 43L120 57Z" fill="{robe}" stroke-width=".8"/>
<path d="M76 57Q100 49 124 57V64Q100 56 76 64Z" fill="{GOLD}"/>
<g stroke-width="1"><circle cx="71" cy="32" r="3" fill="{GOLD}"/><circle cx="129" cy="32" r="3" fill="{GOLD}"/><circle cx="100" cy="24.500" r="3.200" fill="{RED}"/>
<circle cx="86" cy="58.500" r="1.900" fill="#5fb0e8"/><circle cx="100" cy="57" r="2.300" fill="{RED}"/><circle cx="114" cy="58.500" r="1.900" fill="#5fb0e8"/></g>
<path d="M139 150L143 72" stroke="{INK}" stroke-width="5.400"/><path d="M139 150L143 72" stroke="{GOLD}" stroke-width="3"/>
<circle cx="143.300" cy="66" r="6" fill="{GOLD}"/>{pip(s, 143.3, 66, 7)}
<path d="M133 128q8-5 13 1q1 8-7 9q-7 0-6-10Z" fill="#f6d2b0"/><path d="M134 137q6 4 11 0l3 11h-16Z" fill="#fffdf6"/>'''


def queen(s, robe, second, hair):
    petals = "".join(f'<ellipse cx="60.500" cy="88" rx="4" ry="6.500" fill="{RED if s in "HD" else "#fff"}" transform="rotate({a} 60.500 95)" stroke-width="1"/>' for a in range(0, 360, 60))
    pearls = "".join(f'<circle cx="{x}" cy="{y}" r="2.100" fill="#fff" stroke-width=".7"/>' for x, y in ((86, 112), (90.5, 116.5), (95.5, 119), (100, 120), (104.5, 119), (109.5, 116.5), (114, 112)))
    return f'''<path d="M74 58C58 74 66 92 60 108C56 120 64 132 72 134H128C136 132 144 120 140 108C134 92 142 74 126 58Z" fill="{hair}"/>
<path d="M68 82q-3 14-2 26M74 80q-4 20 0 38M132 82q3 14 2 26M126 80q4 20 0 38" fill="none" stroke-width=".8" opacity=".5"/>
<path d="M50 150V136C58 122 72 116 84 112L100 134L116 112C128 116 142 122 150 136V150Z" fill="{robe}"/>
<path d="M92 94V108C89 112 85 113 82 114C88 128 95 134 100 138C105 134 112 128 118 114C115 113 111 112 108 108V94Z" fill="#f9dcc2"/>
<path d="M82 113L100 141L118 113L123 115L100 150L77 115Z" fill="{GOLD}"/><path d="M92 150L100 139L108 150Z" fill="{second}"/>
<path d="M52 140q8-8 16-2M132 138q8-6 16 2" fill="none" stroke="{second}" stroke-width="2.600"/>{pearls}
<circle cx="100" cy="125.500" r="3" fill="{RED}"/>
{face("#f9dcc2", "#d02a3c", "#6a3a22", True)}
<path d="M100 50C86 50 78 62 81 82C85 74 90 66 100 58C110 66 115 74 119 82C122 62 114 50 100 50Z" fill="{hair}"/>
<path d="M78 58Q100 38 122 58L125 40L113 47L107 33L100 44L93 33L87 47L75 40Z" fill="{GOLD}"/>
<g stroke-width=".9"><circle cx="75" cy="39" r="2.400" fill="#fff"/><circle cx="93" cy="32" r="2.400" fill="#fff"/><circle cx="107" cy="32" r="2.400" fill="#fff"/><circle cx="125" cy="39" r="2.400" fill="#fff"/><circle cx="100" cy="48" r="2.300" fill="{RED}"/>
<circle cx="82.500" cy="90" r="2.300" fill="{GOLD}"/><circle cx="117.500" cy="90" r="2.300" fill="{GOLD}"/></g>
<path d="M61 100L66 136" stroke="#2f7a3c" stroke-width="2.600"/><path d="M63 114q-9-2-9-9q8 0 9 9Z" fill="#3f9a4e" stroke-width="1"/>{petals}<circle cx="60.500" cy="95" r="3.600" fill="{GOLD}" stroke-width="1"/>
<path d="M60 128q6-6 12-1q3 7-4 10q-8 1-8-9Z" fill="#f9dcc2"/>'''


def jack(s, robe, second, hair):
    ruff = "".join(f'<circle cx="{x}" cy="{y}" r="6.200" fill="#fffdf6" stroke-width="1.100"/>' for x, y in ((78, 107), (85, 112), (92.5, 115), (100, 116), (107.5, 115), (115, 112), (122, 107)))
    buttons = "".join(f'<circle cx="100" cy="{y}" r="2" fill="{GOLD}" stroke-width=".8"/>' for y in (128, 136, 144))
    return f'''<path d="M50 150V134C58 118 74 112 86 108H114C126 112 142 118 150 134V150Z" fill="{robe}"/>
<path d="M100 108H114C126 112 142 118 150 134V150H100Z" fill="{second}"/>
<path d="M60 150V127M72 150V120" stroke="{second}" stroke-width="3.400"/><path d="M128 150V120M140 150V127" stroke="{robe}" stroke-width="3.400"/>
<path d="M92 92V112H108V92Z" fill="#f4cda8"/>
<path d="M78 60C70 74 72 92 77 99C82 101 86 96 86 90V72H114V90C114 96 118 101 123 99C128 92 130 74 122 60Z" fill="{hair}"/>
{face("#f4cda8", "#c0564a", hair)}
<path d="M84 72Q90 58 100 60Q110 58 116 72Q118 54 100 52Q82 54 84 72Z" fill="{hair}"/>{ruff}{buttons}
<path d="M70 55C70 34 92 27 112 32C126 35 133 46 131 55C112 46 90 46 70 55Z" fill="{robe}"/><path d="M68 58C88 46 114 46 133 58L132 51C112 41 88 41 69 51Z" fill="{GOLD}"/>
<path d="M118 42C126 22 142 24 148 34C142 32 140 36 142 41C136 38 133 42 134 47C128 44 122 46 118 42Z" fill="#fffdf6"/><path d="M119 41Q130 32 144 32" fill="none" stroke-width=".9"/><circle cx="118" cy="43" r="3" fill="{RED}" stroke-width="1"/>
<path d="M62 150L58 62" stroke="{INK}" stroke-width="5"/><path d="M62 150L58 62" stroke="#a87442" stroke-width="2.800"/>
<path d="M58 66L55 52L57.500 40L61 52L60 66Z" fill="#dfe5ec" stroke-width="1.100"/><path d="M59 58C70 56 72 66 68 74C66 68 62 66 59 67ZM57 60L52 63L57.500 67Z" fill="#dfe5ec" stroke-width="1.100"/>
<path d="M55 126q7-5 12 1q2 8-6 9q-7 0-6-10Z" fill="#f4cda8"/>'''


def card(s, r):
    c = RED if s in "HD" else BLACK
    label = {"T": "10", "Q": "D", "J": "B"}.get(r, r)
    corner = text(label, 27 if r != "T" else 28, 15, 41, c, {"T": 0.66, "K": 0.82}.get(r, 0.92), -90 if r == "T" else 0) + pip(s, 27, 79, 33)
    out = [f'<rect x="1.500" y="1.500" width="197" height="297" rx="17" fill="#fffefb" stroke="#b9b4aa" stroke-width="2"/>']
    if r in "KQJ":
        robe, second, hair, bg = LOOK[s]
        half = f'<g stroke="{INK}" stroke-width="1.500" stroke-linejoin="round" stroke-linecap="round">{ {"K": king, "Q": queen, "J": jack}[r](s, robe, second, hair["KQJ".index(r)]) }</g>'
        out += [f'<rect x="50" y="20" width="100" height="260" rx="5" fill="{bg}"/><g clip-path="url(#half)">{half}</g><g transform="rotate(180 100 150)" clip-path="url(#half)">{half}</g>',
                f'<path d="M50 150H150" stroke="{GOLD}" stroke-width="3.400"/><path d="M50 148H150M50 152H150" stroke="{INK}" stroke-width="1"/>',
                f'<rect x="50" y="20" width="100" height="260" rx="5" fill="none" stroke="{INK}" stroke-width="1.800"/>']
    elif r == "A":
        out += [f'<g fill="none" stroke="{c}" stroke-width="1.300" opacity=".45"><circle cx="100" cy="150" r="56"/><circle cx="100" cy="150" r="61" stroke-dasharray="2 5" stroke-linecap="round" stroke-width="2.400"/></g>', pip(s, 100, 150, 82)]
    else:
        spots = [(x, y) for x in (75, 125) for y in (52, 117, 183, 248)] + ([(100, 84.5), (100, 215.5)] if r == "T" else [(100, 150)])
        out += [pip(s, x, y, 37, flip=y > 151) for x, y in spots]
    return "".join(out) + corner + f'<g transform="rotate(180 100 150)">{corner}</g>'


def back():
    return ('<rect x="1.500" y="1.500" width="197" height="297" rx="17" fill="#fffefb" stroke="#b9b4aa" stroke-width="2"/><rect x="11" y="11" width="178" height="278" rx="10" fill="#1d3f86"/>'
            '<rect x="11" y="11" width="178" height="278" rx="10" fill="url(#lat)"/><rect x="18" y="18" width="164" height="264" rx="6" fill="none" stroke="#cfe0ff" stroke-width="2"/>'
            f'<circle cx="100" cy="150" r="38" fill="#1d3f86" stroke="#cfe0ff" stroke-width="2.500"/><circle cx="100" cy="150" r="32" fill="none" stroke="{GOLD}" stroke-width="1.800"/>'
            + "".join(pip(s, 100 + dx, 150 + dy, 21, "#f4f8ff") for s, dx, dy in (("C", 0, -15), ("S", 15, 0), ("H", 0, 15), ("D", -15, 0))))


cells = [card(s, r) for s in SUITS for r in RANKS] + [back()]
body = "".join(f'<svg x="{i % 5 * W}" y="{i // 5 * H}" width="{W}" height="{H}">{c}</svg>' for i, c in enumerate(cells))
print(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {5 * W} {5 * H}" width="{5 * W}" height="{5 * H}"><defs><clipPath id="half"><rect x="50" y="20" width="100" height="130"/></clipPath>'
      '<pattern id="lat" width="16" height="16" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><path d="M0 0H16M0 0V16" stroke="#9dbcf2" stroke-width="2.400"/><circle cx="8" cy="8" r="2.200" fill="#e9b53a"/></pattern></defs>' + body + '</svg>')
