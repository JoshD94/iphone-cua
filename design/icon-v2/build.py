import io, subprocess
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parent
INK = "#161412"
SIGNAL = "#FF5A1F"
DEEP = "#0B0A09"
C = 512


def doc(bg, body):
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="0 0 1024 1024"><rect width="1024" height="1024" fill="{bg}"/>{body}</svg>\n'


def gate(fg, w=104, r=184, h=236, dot=68):
    tot = r + w / 2 + h
    cy = C - tot / 2 + w / 2 + r
    bot = C + tot / 2
    return (f'<path d="M{C - r} {bot} V{cy} A{r} {r} 0 0 1 {C + r} {cy} V{bot}" fill="none" stroke="{fg}" stroke-width="{w}"/>'
            f'<circle cx="{C}" cy="{cy}" r="{dot}" fill="{fg}"/>')


def threshold(fg, bg):
    w, r, top, bot = 84, 168, 300, 740
    cy = top + r
    return (f'<path d="M{C - r} {bot} V{cy} A{r} {r} 0 0 1 {C + r} {cy} V{bot}" fill="none" stroke="{fg}" stroke-width="{w}"/>'
            f'<circle cx="{C}" cy="{bot - 62}" r="62" fill="{fg}"/>')


def ajar(fg, bg):
    return f'<rect x="318" y="272" width="104" height="480" fill="{fg}"/><polygon points="562,312 706,272 706,752 562,712" fill="{fg}"/>'


def keyhole(fg, bg):
    return f'<circle cx="{C}" cy="400" r="128" fill="{fg}"/><rect x="{C - 48}" y="560" width="96" height="200" rx="48" fill="{fg}"/>'


def toggle(fg, bg):
    h, w = 280, 560
    return f'<rect x="{C - w / 2}" y="{C - h / 2}" width="{w}" height="{h}" rx="{h / 2}" fill="{fg}"/><circle cx="{C + w / 2 - h / 2}" cy="{C}" r="{h / 2 - 44}" fill="{bg}"/>'


def split(fg, bg):
    r, g, d = 264, 22, 64
    return (f'<path d="M{C - g} {C - r} A{r} {r} 0 0 0 {C - g} {C + r} Z" fill="{fg}" transform="translate(0,{-d / 2})"/>'
            f'<path d="M{C + g} {C - r} A{r} {r} 0 0 1 {C + g} {C + r} Z" fill="{fg}" transform="translate(0,{d / 2})"/>')


def swing(fg, bg):
    w, R = 72, 440
    hx, hy = C - R / 2, C + R / 2
    return (f'<path d="M{hx} {hy} V{hy - R}" stroke="{fg}" stroke-width="{w}" fill="none"/>'
            f'<path d="M{hx} {hy - R} A{R} {R} 0 0 1 {hx + R} {hy}" stroke="{fg}" stroke-width="{w / 3}" fill="none"/>')


CONCEPTS = [("1 Threshold", threshold), ("2 Ajar", ajar), ("3 Keyhole", keyhole),
            ("4 Toggle", toggle), ("5 Split", split), ("6 Swing", swing)]

FAMILY = {
    "agent-gate": (INK, SIGNAL),
    "agent-gate-dark": (DEEP, SIGNAL),
    "agent-gate-tinted": ("#000000", "#FFFFFF"),
    "runner": (SIGNAL, INK),
}


def render(svg, px):
    png = subprocess.run(["rsvg-convert", "-w", str(px), "-h", str(px)], input=svg.encode(), capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(png)).convert("RGB")


def squircle(px):
    ss = 4
    m = Image.new("L", (px * ss, px * ss), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, px * ss - 1, px * ss - 1], radius=int(px * ss * 0.2237), fill=255)
    return m.resize((px, px), Image.LANCZOS)


def font(size, bold=False):
    return ImageFont.truetype("/System/Library/Fonts/HelveticaNeue.ttc", size, index=1 if bold else 0)


def build():
    svgs = {}
    for name, (bg, fg) in FAMILY.items():
        svgs[name] = doc(bg, gate(fg))
        (OUT / f"{name}.svg").write_text(svgs[name])
        render(svgs[name], 1024).save(OUT / f"{name}-1024.png")

    W, pad = 1200, 60
    sheet = Image.new("RGB", (W, 1400), "#ECEAE5")
    d = ImageDraw.Draw(sheet)
    d.text((pad, 40), "Agent Gate — icon v2", fill=INK, font=font(34, True))
    d.text((pad, 86), f"Two colors: {INK} ink, {SIGNAL} signal orange. Shortlist: 1 and 5. Pick: 1, refined: a gate with the agent waiting inside.", fill="#55524D", font=font(20))
    d.text((pad, 150), "Six concepts", fill=INK, font=font(22, True))
    step = (W - 2 * pad - 120) / 5
    for i, (label, fn) in enumerate(CONCEPTS):
        x = int(pad + i * step)
        sheet.paste(render(doc(INK, fn(SIGNAL, INK)), 120), (x, 190), squircle(120))
        d.text((x, 322), label, fill="#55524D", font=font(17))

    def family_band(y, h, bg, fg_text, title):
        d.rectangle([0, y, W, y + h], fill=bg)
        d.text((pad, y + 28), title, fill=fg_text, font=font(22, True))
        names = list(FAMILY)
        for i, n in enumerate(names):
            x = pad + i * 270
            sheet.paste(render(svgs[n], 180), (x, y + 76), squircle(180))
            sheet.paste(render(svgs[n], 60), (x + 196, y + 196), squircle(60))
            d.text((x, y + 270), n.replace("agent-gate", "app").replace("app-", "app · ").replace("runner", "runner (engine)"), fill=fg_text, font=font(17))

    family_band(380, 330, "#E4E1DA", INK, "Final family on a light Home Screen — 180 px and 60 px")
    family_band(710, 330, "#1C1C1E", "#ECEAE5", "Final family on a dark Home Screen — 180 px and 60 px")

    y = 1040
    d.rectangle([0, y, W, 1400], fill="#2A2C33")
    d.text((pad, y + 28), "60 px in a Home Screen row", fill="#ECEAE5", font=font(22, True))
    dock = [("#8E8E93", "#FFFFFF"), None, ("#3A3A3C", "#ECEAE5"), None, ("#E5E5EA", "#1C1C1E"), ("#636366", "#FFFFFF")]
    filler = ["#4C6EF5", "#2FB344", "#F59F00", "#868E96", "#E64980", "#15AABF"]
    for row, overlay in enumerate([("agent-gate", "runner"), ("agent-gate-dark", "agent-gate-tinted")]):
        for i in range(8):
            x, yy = pad + i * 135, y + 90 + row * 130
            if i == 2:
                im = render(svgs[overlay[0]], 60)
            elif i == 5:
                im = render(svgs[overlay[1]], 60)
            else:
                im = Image.new("RGB", (60, 60), filler[(i + row) % len(filler)])
            sheet.paste(im, (x, yy), squircle(60))
    sheet.save(OUT / "preview.png")


if __name__ == "__main__":
    build()
