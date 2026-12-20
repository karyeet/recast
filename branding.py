"""Runtime game branding shared by the server and catalog workers."""
from html import escape
import os
import re
from string import Template
import unicodedata


def display_name(value):
    name=" ".join(unicodedata.normalize("NFC",value).split()) or "Recast"
    if not name.isprintable() or len(name)>64:
        raise ValueError("GAME_NAME must contain up to 64 printable characters.")
    return name


def product(name):
    # HTTP product identifiers must be ASCII tokens, even for a Unicode title.
    ascii_name=unicodedata.normalize("NFKD",name).encode("ascii","ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+","-",ascii_name).strip("-") or "DubbingGame"


GAME_NAME=display_name(os.getenv("GAME_NAME",""))
PRODUCT=product(GAME_NAME)


def render_page(source,name=GAME_NAME):
    # Split near the middle on a word boundary, or accent the end of a single word.
    spaces=[i for i,c in enumerate(name) if c==" "]
    split=min(spaces,key=lambda i:abs(len(name)-2*i)) if spaces else max(1,len(name)//3)
    first,last=name[:split],name[split:]
    if not spaces:
        while last and unicodedata.combining(last[0]):
            first,last=first+last[0],last[1:]
    left,right=escape(first.upper()),escape(last.upper())
    if spaces and len(name)>10:
        # Both lines share the outline, shadow and gradients in the SVG.
        width=max(len(first),len(last.strip()))
        def line(text,y,fill):
            size=max(1,round(600*len(text)/width))
            return (f'<text x="355" y="{y}" textLength="{size}" lengthAdjust="spacingAndGlyphs" '
                    f'font-size="100" fill="url(#{fill})">{escape(text.upper())}</text>')
        artwork=line(first,85,"cream")+line(last.strip(),175,"gold")
    else:
        width=min(600,120*len(name))
        height=max(82,min(174,round(1400/len(name))))
        artwork=(f'<text x="355" y="{102+height//3}" textLength="{width}" lengthAdjust="spacingAndGlyphs" '
                 f'font-size="{height}" fill="url(#cream)">{left}<tspan fill="url(#gold)">{right}</tspan></text>')
    filename=re.sub(r"[\W_]+","-",name.lower()).strip("-") or "dub"
    return Template(source).substitute(name=escape(name),first=escape(first),last=escape(last),
                                       artwork=artwork,download=escape(filename+".mp4")).encode("utf-8")
