"""Rebuild Deck's Dock and tray assets from the monochrome mark with librsvg."""
from pathlib import Path
import subprocess
import re

assets = Path(__file__).resolve().parents[1] / "assets"
master = (assets / "mark.svg").read_text()
shape = re.search(r'<path .*?/>', master).group()
def render(name, svg, size):
    subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), "-o", str(assets / name)],
                   input=svg.encode(), check=True)

render("tray.png", master.replace("currentColor", "white"), 32)
render("Deck.png", f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
<rect x="96" y="96" width="832" height="832" rx="188" fill="#121316" stroke="#313236" stroke-width="4"/>
<g transform="translate(224 197) scale(18)" color="white">{shape}</g>
</svg>''', 1024)
