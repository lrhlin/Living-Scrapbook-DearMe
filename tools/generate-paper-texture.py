"""Generate the transparent grain and fibres used by scrapbook paper."""
from pathlib import Path
from io import BytesIO
import random
from PIL import Image, ImageDraw, ImageFilter


def make_texture() -> bytes:
    rng = random.Random(821)
    width, height = 600, 800
    cloud = Image.new("L", (30, 40))
    cloud.putdata([rng.randrange(45, 210) for _ in range(30*40)])
    cloud = cloud.resize((width, height), Image.Resampling.BICUBIC).filter(ImageFilter.GaussianBlur(12))
    grain = Image.new("RGBA", (width, height))
    pixels = []
    for value in cloud.getdata():
        shade = max(-42, min(42, int(rng.gauss(0, 9) + (value-128)*0.28)))
        pixels.append((102, 78, 43, abs(shade)) if shade < 0 else (255, 255, 245, shade))
    grain.putdata(pixels)
    fibres = ImageDraw.Draw(grain)
    for _ in range(1450):
        x,y = rng.randrange(width),rng.randrange(height)
        length = rng.randrange(2, 10)
        fibres.line((x,y,x+length,y+rng.choice((-2,-1,1,2))),fill=(125,99,65,rng.randrange(10,32)),width=1)
    output = BytesIO()
    grain.save(output, format="PNG")
    return output.getvalue()


if __name__ == "__main__":
    destination = Path(__file__).resolve().parents[1] / "backend/app/static/paper-texture.png"
    destination.write_bytes(make_texture())
    print(destination)
