"""Build architecture diagram (SVG+PNG) and cover (PNG) with code only.

    python3 docs/build_assets.py

No AI image generation is used; see prompt-log.md for hashes.
"""
import hashlib
import pathlib

from PIL import Image, ImageDraw, ImageFont

HERE = pathlib.Path(__file__).resolve().parent
BG, INK, MUTED = (13, 17, 23), (230, 237, 243), (139, 148, 158)
ACCENT, GREEN, AMBER, RED = (88, 166, 255), (63, 185, 80), (210, 153, 34), (248, 81, 73)
BOX = (22, 27, 34)

# (x, y, w, h, title, subtitle, color)
BOXES = [
    (40, 90, 200, 84, "Lead intake", "form / webhook / email\nheader-auth, idempotency", ACCENT),
    (290, 90, 200, 84, "Validate + clean", "email, intl phone,\nanti-spam, injection-safe", ACCENT),
    (540, 90, 220, 84, "Classify (LLM)", "prompt + JSON schema\nfallback if off-contract", AMBER),
    (810, 90, 200, 84, "Ambiguous?", "confidence < 0.70\n-> human queue", AMBER),
    (810, 250, 200, 84, "Human queue", "approve / edit / reject\nAirtable-backed", AMBER),
    (540, 250, 220, 84, "Search before create", "dedupe email -> phone\n409 = update, never dup", GREEN),
    (290, 250, 200, 84, "HubSpot", "contact + deal\nretry, Retry-After", GREEN),
    (40, 250, 200, 84, "Airtable mirror", "upsert on dedupe_key\nops-visible copy", GREEN),
    (40, 410, 200, 84, "Slack hot alert", "score >= 75, new only\nmasked email", RED),
    (290, 410, 200, 84, "DLQ + replay", "CRM failure -> queue\nbackoff, max attempts", RED),
    (540, 410, 220, 84, "Structured logs", "JSON, correlation_id\nPII redacted", MUTED),
    (810, 410, 200, 84, "Daily report", "outcome / tier / source\nqueue + DLQ depth", MUTED),
]
ARROWS = [(0, 1), (1, 2), (2, 3), (3, 4), (3, 5), (4, 5), (5, 6), (6, 7),
          (7, 8), (6, 9), (2, 10), (7, 11)]
W, H = 1050, 560


def font(size, bold=False):
    for path in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
                 else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            return ImageFont.load_default()


def center(b):
    return b[0] + b[2] // 2, b[1] + b[3] // 2


def draw_png(path):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((40, 30), "CRM Lead Pipeline — architecture (reference implementation, contract-tested)",
           font=font(24, True), fill=INK)
    for a, b in ARROWS:
        x1, y1 = center(BOXES[a]); x2, y2 = center(BOXES[b])
        d.line([x1, y1, x2, y2], fill=MUTED, width=2)
        d.ellipse([x2 - 4, y2 - 4, x2 + 4, y2 + 4], fill=MUTED)
    for x, y, w, h, title, sub, color in BOXES:
        d.rounded_rectangle([x, y, x + w, y + h], 10, fill=BOX, outline=color, width=2)
        d.text((x + 14, y + 10), title, font=font(17, True), fill=INK)
        for i, line in enumerate(sub.split("\n")):
            d.text((x + 14, y + 36 + i * 18), line, font=font(13), fill=MUTED)
    d.text((40, H - 34), "Every lead ends in one explicit outcome: accepted / duplicate-updated / "
           "queued-human / rejected / DLQ. Not live-tested.",
           font=font(14), fill=MUTED)
    img.save(path)


def draw_svg(path):
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;")
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
             f'viewBox="0 0 {W} {H}">',
             f'<rect width="{W}" height="{H}" fill="rgb{BG}"/>',
             f'<text x="40" y="52" font-family="sans-serif" font-size="24" '
             f'font-weight="bold" fill="rgb{INK}">CRM Lead Pipeline — architecture '
             f'(reference implementation, contract-tested)</text>']
    for a, b in ARROWS:
        x1, y1 = center(BOXES[a]); x2, y2 = center(BOXES[b])
        parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" '
                     f'stroke="rgb{MUTED}" stroke-width="2"/>')
        parts.append(f'<circle cx="{x2}" cy="{y2}" r="4" fill="rgb{MUTED}"/>')
    for x, y, w, h, title, sub, color in BOXES:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" '
                     f'fill="rgb{BOX}" stroke="rgb{color}" stroke-width="2"/>')
        parts.append(f'<text x="{x+14}" y="{y+28}" font-family="sans-serif" '
                     f'font-size="17" font-weight="bold" fill="rgb{INK}">{esc(title)}</text>')
        for i, line in enumerate(sub.split("\n")):
            parts.append(f'<text x="{x+14}" y="{y+52+i*18}" font-family="sans-serif" '
                         f'font-size="13" fill="rgb{MUTED}">{esc(line)}</text>')
    parts.append(f'<text x="40" y="{H-14}" font-family="sans-serif" font-size="14" '
                 f'fill="rgb{MUTED}">Every lead ends in one explicit outcome. '
                 f'Not live-tested.</text></svg>')
    path.write_text("\n".join(parts))


def draw_cover(path):
    img = Image.new("RGB", (1280, 720), BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1280, 10], fill=ACCENT)
    d.text((80, 120), "CRM Lead Pipeline", font=font(64, True), fill=INK)
    d.text((80, 210), "Inbound lead → classified → deduplicated → HubSpot + Airtable",
           font=font(28), fill=MUTED)
    lines = ["Search-before-create dedupe (409 = update, never a duplicate)",
             "LLM classification with schema contract + deterministic fallback",
             "Human queue for ambiguous leads · Slack alert for hot leads",
             "DLQ + replay · structured logs · daily report",
             "n8n workflows + runnable Python reference · local tests, contract-tested"]
    for i, line in enumerate(lines):
        d.text((80, 300 + i * 52), "▸ " + line, font=font(24), fill=INK)
    d.text((80, 620), "Spec / portfolio sample — not a client system, not live-tested.",
           font=font(22), fill=AMBER)
    img.save(path)


if __name__ == "__main__":
    draw_png(HERE / "architecture.png")
    draw_svg(HERE / "architecture.svg")
    draw_cover(HERE / "cover.png")
    for name in ("architecture.png", "architecture.svg", "cover.png"):
        data = (HERE / name).read_bytes()
        print(name, len(data), hashlib.sha256(data).hexdigest())
