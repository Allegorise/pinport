"""Generate the PinPort app icon (Pinterest-red badge + download arrow)."""
from PIL import Image, ImageDraw, ImageFont

S = 256
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

RED = (230, 0, 35, 255)        # Pinterest red
WHITE = (255, 255, 255, 255)

# Rounded-square background
d.rounded_rectangle([6, 6, S - 6, S - 6], radius=58, fill=RED)

# Big "P" (upper area)
try:
    font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 150)
except OSError:
    font = ImageFont.load_default()
text = "P"
bbox = d.textbbox((0, 0), text, font=font)
tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
d.text(((S - tw) / 2 - bbox[0], 30 - bbox[1]), text, font=font, fill=WHITE)

# Download arrow (lower area)
cx = S / 2
top = 150
# stem
d.rounded_rectangle([cx - 11, top, cx + 11, top + 34], radius=5, fill=WHITE)
# arrowhead
d.polygon([(cx - 33, top + 22), (cx + 33, top + 22), (cx, top + 58)], fill=WHITE)
# tray / baseline
d.rounded_rectangle([cx - 46, top + 66, cx + 46, top + 80], radius=7, fill=WHITE)

img.save("app.png")
img.save("app.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                           (64, 64), (128, 128), (256, 256)])
print("wrote app.png and app.ico")
