#!/usr/bin/env python3
"""Fills template.html with a questions file, after checking the data.

Usage: python3 build.py questions.json output/index.html [--theme <name|path>]
       python3 build.py --apercu output/preview.html [--langue en] [theme ...]

Theme: --theme, else the quiz's "theme" field, else ~/.claude/quizz-theme.json, else bubble. The built-in
themes are in themes/; a personal theme starts from a base and only gives what changes. Colors with too little
contrast are corrected here (just enough, hue kept) and every correction is printed.

Language: the quiz's "langue" field ("fr" by default, or "en") picks the interface texts, stored in
languages/<code>.json and put in place of the template's {{key}} markers. The quiz data itself stays exactly
as Claude wrote it, in the person's language.

The replacement is done here rather than with sed: an "&" or a "/" in the text breaks
nothing, the name is escaped for <title>, and every "<" in the JSON becomes \\u003c so it can never
close the <script> tag that holds it.
"""
import colorsys
import hashlib
import html
import json
import math
import re
import struct
import sys
from html.parser import HTMLParser
from pathlib import Path

SEGMENT = re.compile(r"^[A-Za-z0-9_.~:@+-]{1,60}$")
TYPES = ("choix", "multi", "texte")
FORMATS = ("slack", "markdown", "texte")
CONTEXTE_MAX = 12000  # global context for "Dig in", in characters
FOND_MAX = 8000  # a question's background (fond)
POIDS = ("leger", "moyen", "lourd")  # weight of an option's "implique"
IMPLIQUE_MAX = 400
# A duration in figures ("2 days", "30 min"): never in an "implique", which only says what the code shows.
# An effort estimate (days, weeks, sprints...), not a factual value such as "a 12 s delay".
DUREE = re.compile(r"\d+(?:[.,]\d+)?\s*(?:j|jours?|sem|semaines?|sprints?|days?|weeks?|jours?-homme|heures? de (?:travail|dev))\b",
                   re.IGNORECASE)
VISUELS_PAR_QUESTION = 4
VISUEL_ALT_MAX = 600
VISUEL_LEGENDE_MAX = 240
VISUEL_CODE_MAX = 20000  # html + css of a drawn visual, in characters: it goes into the page and into "Dig in"
VISUEL_COTE_MAX = 100000  # side length read from a file: beyond this, the file is hostile or damaged
VISUEL_TOILE_BORNES = (80, 2400)
# Publishing limits of an artifact: 15 MB per file, 64 MB and 255 files per publish (the page is one of them).
IMAGE_OCTETS_MAX = 15 * 1024 * 1024
IMAGES_OCTETS_MAX = 64 * 1024 * 1024
IMAGES_NOMBRE_MAX = 254
IMAGE_LOURDE = 3 * 1024 * 1024  # beyond this, the build says so: the page loads slowly

# A drawn visual is a live image: no script, no element that loads or embeds something else, and nothing
# external (a published page has no network). Refused here to give a clear error rather than a broken rendering.
# This is not the security barrier: html.parser does not split HTML the way a browser does. The barrier is
# visuelPropre in the template, which filters the tree as actually parsed.
BALISES_INTERDITES = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "link", "meta", "base",
                      "html", "head", "body", "title", "noscript", "template", "slot"}
ATTRS_URL = {"src", "href", "xlink:href", "poster", "action", "formaction", "data", "background", "ping"}
URL_PERMISE = re.compile(r"^\s*(?:#|data:image/|$)", re.IGNORECASE)
CSS_URL = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)\s]*))""", re.IGNORECASE)
CSS_INTERDIT = re.compile(r"@import|image-set\(|(?<![\w-])src\(", re.IGNORECASE)
CSS_ECHAPPE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?|\\(.)")
CSS_RACINE = re.compile(r"(?<![\w.#-])(?:html|body)\b(?=[^{}]*\{)|:root\b", re.IGNORECASE)


def css_lisible(css):
    """The CSS as the browser reads it: u\\72l( means url(, and comments don't count."""
    def un(m):
        if m.group(2):
            return m.group(2)
        n = int(m.group(1), 16)
        return chr(n) if 0 < n <= 0x10FFFF else ""
    return CSS_ECHAPPE.sub(un, re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL))


def erreurs_css(css):
    err = []
    css = css_lisible(css)
    if CSS_INTERDIT.search(css):
        err.append("@import, image-set() and src() are refused: a published page loads nothing from elsewhere")
    for m in CSS_URL.finditer(css):
        cible = next((g for g in m.groups() if g is not None), "")
        if not URL_PERMISE.match(cible):
            err.append(f"url({cible[:60]}): only data:image and # anchors are allowed, a published page loads nothing from elsewhere")
            break
    if CSS_RACINE.search(css):
        err.append("selector html, body or :root: the visual has its own tree, they reach nothing in it; use :host or a class")
    return err


class LectureVisuel(HTMLParser):
    """Collects what a drawn visual is not allowed to contain."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.erreurs, self.pile = [], []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in BALISES_INTERDITES:
            self.erreurs.append(f"<{tag}> tag forbidden: a visual is a live image, with no script or external content")
        for nom, val in attrs:
            nom = nom.lower()
            if nom.startswith("on"):
                self.erreurs.append(f"{nom} attribute forbidden: no script in a visual")
            elif nom == "srcset":
                self.erreurs.append("srcset refused: a single src is enough for a visual")
            elif nom in ATTRS_URL and not URL_PERMISE.match(val or ""):
                self.erreurs.append(f"{nom}={(val or '')[:60]!r}: only data:image and # anchors are allowed")
            elif "url(" in (val or "").lower() or nom == "style":
                self.erreurs += [e for e in erreurs_css(val or "") if not e.startswith("selector")]
        self.pile.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.pile.pop()

    def handle_endtag(self, tag):
        if tag.lower() in self.pile:
            while self.pile.pop() != tag.lower():
                pass

    def handle_data(self, data):
        if self.pile and self.pile[-1] == "style":
            self.erreurs += erreurs_css(data)


def check_visuel(v, where, errors):
    """A visual: drawn {"html", "css"?, "largeur"?, "hauteur"?} or a file {"src"}, with "alt" and "legende"?.
    alt is required: it is the fallback text, and all Claude has when it cannot look."""
    if not isinstance(v, dict) or set(v) - {"html", "css", "largeur", "hauteur", "src", "alt", "legende"}:
        errors.append(f"{where}: a visual must look like {{\"html\": \"<div>...</div>\", \"css\": \"...\", \"alt\": \"what it shows\"}} "
                      "or {\"src\": \"capture.png\", \"alt\": \"what it shows\"}")
        return
    alt = v.get("alt")
    if not isinstance(alt, str) or not alt.strip():
        errors.append(f"{where}: visual without alt (what it shows, concretely: fallback text and description for Claude)")
    elif len(alt) > VISUEL_ALT_MAX:
        errors.append(f"{where}: alt too long ({len(alt)} characters, {VISUEL_ALT_MAX} at most)")
    leg = v.get("legende")
    if leg is not None and (not isinstance(leg, str) or not leg.strip()):
        errors.append(f"{where}: legende: must be non-empty text (or remove the field)")
    elif leg is not None and len(leg) > VISUEL_LEGENDE_MAX:
        errors.append(f"{where}: legende too long ({len(leg)} characters, {VISUEL_LEGENDE_MAX} at most)")
    if ("html" in v) == ("src" in v):
        errors.append(f"{where}: a visual has either html (drawn) or src (file), not both")
        return
    if "src" in v:
        if set(v) & {"css", "largeur", "hauteur"}:
            errors.append(f"{where}: css, largeur and hauteur only apply to a drawn visual (html)")
        src = v["src"]
        if not isinstance(src, str) or not src.strip():
            errors.append(f"{where}: src: must be a file path, absolute or relative to the JSON")
        elif re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", src) or src.startswith("//"):
            errors.append(f"{where}: src {src[:60]!r}: must be a local file, not a URL (a published page loads "
                          "nothing from elsewhere); download it first, or draw the visual in html")
        return
    code, css = v["html"], v.get("css", "")
    if not isinstance(code, str) or not code.strip():
        errors.append(f"{where}: html: must be the visual's code, not empty")
        return
    if not isinstance(css, str):
        errors.append(f"{where}: css: must be text")
        return
    if len(code) + len(css) > VISUEL_CODE_MAX:
        errors.append(f"{where}: visual too long ({len(code) + len(css)} characters of html and css, {VISUEL_CODE_MAX} at most)")
    # No default canvas: an imposed value had everything drawn in landscape. The shape follows what is shown.
    for k in ("largeur", "hauteur"):
        if k not in v:
            errors.append(f"{where}: {k} missing: choose the canvas to fit what you show (phone screen 390 x 844, "
                          "square card 480 x 480, desktop page 1280 x 800, single button 360 x 160...), not a size out of habit")
        elif (isinstance(v[k], bool) or not isinstance(v[k], int)
              or not VISUEL_TOILE_BORNES[0] <= v[k] <= VISUEL_TOILE_BORNES[1]):
            errors.append(f"{where}: {k}: must be an integer from {VISUEL_TOILE_BORNES[0]} to {VISUEL_TOILE_BORNES[1]} (canvas px)")
    if "<![" in code or "<?" in code:
        errors.append(f"{where}: visual: <![ and <? are refused (CDATA, instructions): write plain HTML")
        return
    if re.search(r"&(?:mdash|#0*8212|#x0*2014);?", code, re.IGNORECASE) or re.search(r"\\0*2014", code + css):
        errors.append(f"{where}: visual: encoded em dash (entity or \\2014), replace it with a plain hyphen or rephrase")
    lecture = LectureVisuel()
    try:
        lecture.feed(code)
        lecture.close()
    except (AssertionError, NotImplementedError, ValueError):
        errors.append(f"{where}: visual: unreadable html, write plain HTML")
        return
    for e in dict.fromkeys(lecture.erreurs + erreurs_css(css)):
        errors.append(f"{where}: visual: {e}")


def visuels_du_quiz(data):
    """Every visual of the quiz, with where it is: [(where, visual)]. Objects only, the shape was checked before."""
    out = []
    for q in data.get("questions") or []:
        if not isinstance(q, dict):
            continue
        v = q.get("visuel")
        for x in v if isinstance(v, list) else [v] if v is not None else []:
            if isinstance(x, dict):
                out.append((f"question {q.get('id', '?')}", x))
        for o in q.get("options") or [] if isinstance(q.get("options"), list) else []:
            if isinstance(o, dict) and isinstance(o.get("visuel"), dict):
                out.append((f"question {q.get('id', '?')}, option {o.get('k', '?')}", o["visuel"]))
    return out


def dimensions_svg(octets):
    texte = octets.decode("utf-8", "replace")
    racine = re.search(r"<svg\b[^>]*>", texte, re.IGNORECASE)
    if not racine:
        return None
    vb = re.search(r"""(?<![\w:-])viewBox\s*=\s*["']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)""", racine.group(0), re.IGNORECASE)
    if vb:
        return float(vb.group(1)), float(vb.group(2))
    w = re.search(r"""(?<![\w:-])width\s*=\s*["']\s*([\d.]+)(?:px)?\s*["']""", racine.group(0), re.IGNORECASE)
    h = re.search(r"""(?<![\w:-])height\s*=\s*["']\s*([\d.]+)(?:px)?\s*["']""", racine.group(0), re.IGNORECASE)
    return (float(w.group(1)), float(h.group(1))) if w and h else None


def orientation_jpeg(octets):
    """EXIF orientation of a JPEG (1 to 8), 1 without readable EXIF."""
    i = 2
    while i + 4 < len(octets) and octets[i] == 0xFF:
        m = octets[i + 1]
        n = struct.unpack(">H", octets[i + 2:i + 4])[0]
        if m == 0xDA:
            break
        if m == 0xE1 and octets[i + 4:i + 10] == b"Exif\x00\x00":
            t = octets[i + 10:i + 2 + n]
            if t[:2] not in (b"II", b"MM"):
                return 1
            e = "<" if t[:2] == b"II" else ">"
            ifd = struct.unpack(e + "I", t[4:8])[0]
            for j in range(struct.unpack(e + "H", t[ifd:ifd + 2])[0]):
                a = ifd + 2 + 12 * j
                if struct.unpack(e + "H", t[a:a + 2])[0] == 0x0112:
                    return struct.unpack(e + "H", t[a + 8:a + 10])[0]
            return 1
        i += 2 + n
    return 1


def format_image(octets, nom):
    """(extension, width, height) read from the file itself, not from its name: a misnamed capture passes,
    another format or an unreadable header does not. None otherwise. Only the header is read: a file cut off further
    on passes here, and the page then says "Visual not found"."""
    try:
        if octets[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", octets[16:24])
            return "png", w, h
        if octets[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", octets[6:10])
            return "gif", w, h
        if octets[:2] == b"\xff\xd8":
            # A phone photo is often stored lying down, with an EXIF orientation that the browser applies:
            # without the swap, the reserved space would have the inverse shape of the displayed image.
            tourne = orientation_jpeg(octets) in (5, 6, 7, 8)
            i = 2
            while i + 9 < len(octets):
                if octets[i] != 0xFF:
                    i += 1
                    continue
                m = octets[i + 1]
                if m == 0xFF:
                    i += 1
                elif m == 0xD8 or m == 0x01 or 0xD0 <= m <= 0xD7:
                    i += 2
                elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", octets[i + 5:i + 9])
                    return ("jpg", h, w) if tourne else ("jpg", w, h)
                else:
                    i += 2 + struct.unpack(">H", octets[i + 2:i + 4])[0]
            return None
        if octets[:4] == b"RIFF" and octets[8:12] == b"WEBP":
            bloc = octets[12:16]
            if bloc == b"VP8 ":
                w, h = struct.unpack("<HH", octets[26:30])
                return "webp", w & 0x3FFF, h & 0x3FFF
            if bloc == b"VP8L" and len(octets) >= 25:
                b = int.from_bytes(octets[21:25], "little")
                return "webp", (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
            if bloc == b"VP8X" and len(octets) >= 30:
                return "webp", int.from_bytes(octets[24:27], "little") + 1, int.from_bytes(octets[27:30], "little") + 1
            return None
        if nom.lower().endswith(".svg"):
            d = dimensions_svg(octets)
            return ("svg", d[0], d[1]) if d else None
    except (struct.error, ValueError, IndexError):
        return None
    return None


def preparer_images(data, racine, erreurs):
    """Completes each visual: w and h (the canvas of a drawn one, else the size read from the file) reserve its space
    before loading. A file is checked and src becomes images/<hash>.<ext>: the neutral name says nothing about the
    content (blind comparison), a repeated image is published only once and a new version changes URL.
    Returns {published path: bytes}."""
    fichiers, reperes = {}, []
    for ou, im in visuels_du_quiz(data):
        if isinstance(im.get("html"), str):
            im["w"], im["h"] = im.pop("largeur"), im.pop("hauteur")
            continue
        src = im.get("src")
        if not isinstance(src, str) or not src.strip() or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", src) or src.startswith("//"):
            continue  # already reported by check_visuel
        try:
            chemin = Path(src).expanduser()
            if not chemin.is_absolute():
                chemin = racine / chemin
            octets = chemin.read_bytes()
        except (OSError, RuntimeError, ValueError) as e:
            erreurs.append(f"{ou}: image {src!r} unreadable ({getattr(e, 'strerror', None) or e})")
            continue
        fmt = format_image(octets, chemin.name)
        if not fmt or not all(math.isfinite(c) and 0 < c <= VISUEL_COTE_MAX for c in fmt[1:]):
            erreurs.append(f"{ou}: image {src!r}: format not recognized or file damaged (PNG, JPEG, GIF, WebP, or SVG with "
                           "a viewBox; convert a HEIC first, for example with sips -s format jpeg)")
            continue
        if len(octets) > IMAGE_OCTETS_MAX:
            erreurs.append(f"{ou}: image {src!r} too heavy ({len(octets) / 1048576:.1f} MB, "
                           f"{IMAGE_OCTETS_MAX // 1048576} MB at most): shrink it first")
            continue
        publie = f"images/{hashlib.sha256(octets).hexdigest()[:16]}.{fmt[0]}"
        fichiers[publie] = octets
        reperes.append((im, publie, fmt[1], fmt[2]))
    total = sum(len(o) for o in fichiers.values())
    if total > IMAGES_OCTETS_MAX:
        erreurs.append(f"images: {total / 1048576:.1f} MB in total, {IMAGES_OCTETS_MAX // 1048576} MB at most per publish")
    if len(fichiers) > IMAGES_NOMBRE_MAX:
        erreurs.append(f"images: {len(fichiers)} files, {IMAGES_NOMBRE_MAX} at most per publish")
    for im, publie, w, h in reperes:
        im["src"], im["w"], im["h"] = publie, w, h
    return fichiers


def check_implique(o, where, errors):
    """An option's "implique": {"poids": "leger" | "moyen" | "lourd", "texte": one concrete sentence}. Written from the
    code, only when there is something to say; never a duration or a made-up figure."""
    if "implique" not in o:
        return
    imp = o["implique"]
    w = f"{where}, option {o.get('k', '?')}: implique"
    if not isinstance(imp, dict) or set(imp) - {"poids", "texte"}:
        errors.append(f"{w} must look like {{\"poids\": \"leger|moyen|lourd\", \"texte\": \"...\"}}")
        return
    if imp.get("poids") not in POIDS:
        errors.append(f"{w}: poids {imp.get('poids')!r}, expected one of {', '.join(POIDS)}")
    t = imp.get("texte")
    if not isinstance(t, str) or not t.strip():
        errors.append(f"{w}: texte must be non-empty text (or remove the field when there is nothing to say)")
    elif len(t) > IMPLIQUE_MAX:
        errors.append(f"{w}: texte too long ({len(t)} characters, {IMPLIQUE_MAX} at most)")
    elif "\u2014" in t:
        errors.append(f"{w}: em dash (U+2014), replace it with a plain hyphen or rephrase")
    elif DUREE.search(t):
        errors.append(f"{w}: duration in figures ({DUREE.search(t).group(0)!r}): say what the code requires, without estimating a duration")


def check_si(q, where, avant, bloquantes, errors):
    """"si" (condition): {id: key | [keys]}, each id being an earlier question of type choix or multi.

    A conditional blocking question requires blocking parents: in "Blocking only" mode, a non-blocking
    parent is hidden, so never answered, and the blocking question would vanish with it as not applicable.
    """
    if "si" not in q:
        return
    si = q["si"]
    if not isinstance(si, dict) or not si:
        errors.append(f"{where}: si must look like {{\"Q2\": \"b\"}} or {{\"Q2\": [\"b\", \"c\"]}}")
        return
    if q.get("cadrage"):
        errors.append(f"{where}: the framing question (cadrage) cannot be conditional")
    for ref, want in si.items():
        if ref not in avant:
            errors.append(f"{where}: si points to {ref!r}, which is not an earlier choix or multi question")
            continue
        ks = want if isinstance(want, list) else [want]
        if not ks or any(not isinstance(k, str) for k in ks):
            errors.append(f"{where}: si[{ref!r}] must be a key or a list of keys")
            continue
        inconnues = [k for k in ks if k not in avant[ref][1]]
        if inconnues:
            errors.append(f"{where}: si[{ref!r}]: unknown key(s) {', '.join(inconnues)}")
        if q.get("bloquant") is True and ref not in bloquantes:
            errors.append(f"{where}: blocking, but depends on {ref}, which is not; set \"bloquant\": true on {ref} "
                          "(otherwise \"Blocking only\" mode hides it along with its parent) or remove bloquant here")


def check_prediction(q, where, kind, keys, errors):
    """"prediction": one key (choix) or a list of distinct keys (multi), never toi."""
    if "prediction" not in q:
        return
    p = q["prediction"]
    if kind == "choix":
        if not isinstance(p, str) or p not in keys:
            errors.append(f"{where}: prediction must be an existing option key (not toi)")
    elif (not isinstance(p, list) or not p or any(not isinstance(k, str) or k not in keys for k in p)
          or len(set(p)) != len(p)):
        errors.append(f"{where}: prediction of a multi: must be a list of existing keys, without duplicates")


def check(data):
    errors = []
    if "langue" in data and data["langue"] not in langues_livrees():
        errors.append(f"langue: must be {' or '.join(repr(x) for x in langues_livrees())} (language of the quiz interface, "
                      f"{LANGUE_DEF!r} without the field), not {data['langue']!r}")
    for key in ("nom", "titre", "questions"):
        if not data.get(key):
            errors.append(f"missing field: {key}")
    for key in ("nom", "titre", "eyebrow", "intro"):
        if key in data and not isinstance(data[key], str):
            errors.append(f"{key}: must be text")
    if "equipe" in data and not isinstance(data["equipe"], bool):
        errors.append("equipe: must be true (quiz with others) or false; without the field, the quiz is solo")
    if "theme" in data and not (isinstance(data["theme"], str) and data["theme"].strip()):
        errors.append("theme: must be the name of a built-in theme or the path to a theme file")
    seul = data.get("seul")
    if seul is not None and not (isinstance(seul, list) and all(isinstance(t, str) and t for t in seul)):
        errors.append("seul: must be a list of sentences")
    if "questions" in data and not isinstance(data["questions"], list):
        errors.append("questions: must be a list")
        data["questions"] = []
    tour = data.setdefault("tour", "t1")
    if not isinstance(tour, str) or not SEGMENT.match(tour) or tour in (".", ".."):
        errors.append(f"invalid tour: {tour!r} (letters, digits, _ - . ~ : @ +)")

    ctx = data.get("contexte")
    if ctx is not None:
        if not isinstance(ctx, str) or not ctx.strip():
            errors.append("contexte: must be non-empty text (the background that \"Dig in\" passes to Claude), or remove the field")
        elif len(ctx) > CONTEXTE_MAX:
            errors.append(f"contexte too long ({len(ctx)} characters, {CONTEXTE_MAX} at most): keep the essentials")

    seen = set()
    avant = {}  # id -> (type, possible keys) of the questions already seen, for "si"
    bloquantes = set()  # ids of the blocking questions already seen
    for i, q in enumerate(data.get("questions") or [], 1):
        if not isinstance(q, dict):
            errors.append(f"question {i}: must be an object")
            continue
        where = f"question {i} ({q.get('id', 'no id')})"
        qid = q.get("id")
        if not isinstance(qid, str) or not SEGMENT.match(qid):
            errors.append(f"{where}: id missing or invalid")
        elif qid in seen:
            errors.append(f"{where}: duplicate id")
        seen.add(qid)
        kind = q.setdefault("type", "choix")
        if kind not in TYPES:
            errors.append(f"{where}: type {kind!r}, expected one of {', '.join(TYPES)}")
        if not q.get("titre"):
            errors.append(f"{where}: titre missing")
        if "bloquant" in q and not isinstance(q["bloquant"], bool):
            errors.append(f"{where}: bloquant must be true or false")
        if "fond" in q:
            # Detailed background for "Dig in": only Claude (on the page side) reads it, the question does not show it.
            fond = q["fond"]
            if not isinstance(fond, str) or not fond.strip():
                errors.append(f"{where}: fond must be non-empty text (or remove the field)")
            elif len(fond) > FOND_MAX:
                errors.append(f"{where}: fond too long ({len(fond)} characters, {FOND_MAX} at most)")
            elif q.get("cadrage"):
                errors.append(f"{where}: no fond on the framing question (cadrage): \"Dig in\" is not offered there")
        if "image" in q:
            errors.append(f"{where}: image is now called visuel: {{\"src\": \"capture.png\", \"alt\": \"what it shows\"}}")
        if "visuel" in q:
            vs = q["visuel"] if isinstance(q["visuel"], list) else [q["visuel"]]
            if not vs or len(vs) > VISUELS_PAR_QUESTION:
                errors.append(f"{where}: visuel: must be a single one, or a list of 1 to {VISUELS_PAR_QUESTION}")
            for v in vs:
                check_visuel(v, where, errors)
        check_si(q, where, avant, bloquantes, errors)
        # "implique" lives on an option of a choix or multi: not on the question, nor on a texte or framing question.
        if "implique" in q:
            errors.append(f"{where}: implique goes on an option (choix or multi), not on the question")
        if (q.get("cadrage") or kind == "texte") and isinstance(q.get("options"), list) and any(
                isinstance(o, dict) and "implique" in o for o in q["options"]):
            errors.append(f"{where}: no implique on a {'framing (cadrage)' if q.get('cadrage') else 'texte'} question")
        if (q.get("cadrage") or kind == "texte") and isinstance(q.get("options"), list) and any(
                isinstance(o, dict) and "visuel" in o for o in q["options"]):
            errors.append(f"{where}: no option visuel on a {'framing (cadrage)' if q.get('cadrage') else 'texte'} question "
                          "(put it on the question)")
        if q.get("bloquant") is True and isinstance(qid, str):
            bloquantes.add(qid)
        if q.get("cadrage"):
            # The three options of the framing question are fixed, added by the page.
            if i != 1:
                errors.append(f"{where}: the framing question (cadrage) must be the first one")
            if kind != "choix" or q.get("options"):
                errors.append(f"{where}: a framing question (cadrage) has no type or options (the page adds them)")
            if not q.get("contexte"):
                errors.append(f"{where}: cadrage without contexte (what you understood, in two or three sentences)")
            if "prediction" in q:
                errors.append(f"{where}: no prediction on the framing question (cadrage)")
            if isinstance(qid, str):
                avant[qid] = ("choix", {"a", "b"})
                bloquantes.add(qid)  # always visible, even in "Blocking only" mode
            continue
        if kind in ("choix", "multi"):
            opts = q.get("options") or []
            if not isinstance(opts, list):
                errors.append(f"{where}: options must be a list [{{\"k\": \"a\", \"texte\": ...}}]")
                opts = []
            elif not 2 <= len(opts) <= 8:
                errors.append(f"{where}: must have 2 to 8 options (\"Your call\" is added automatically)")
            for j, o in enumerate(opts, 1):
                if not isinstance(o, dict):
                    errors.append(f"{where}: option {j}: must be an object {{\"k\": \"a\", \"texte\": ...}}")
                else:
                    check_implique(o, where, errors)
                    if "visuel" in o:
                        if isinstance(o["visuel"], list):
                            errors.append(f"{where}, option {o.get('k', '?')}: only one visuel per option")
                        else:
                            check_visuel(o["visuel"], f"{where}, option {o.get('k', '?')}", errors)
            opts = [o for o in opts if isinstance(o, dict)]
            keys = [o.get("k") for o in opts]
            if len(set(keys)) != len(keys) or any(not isinstance(k, str) or not k or k == "toi" for k in keys):
                errors.append(f"{where}: option keys (k) missing, duplicated or reserved (toi)")
            elif keys != list("abcdefgh"[:len(keys)]):
                errors.append(f"{where}: option keys (k) must be a, b, c... in order (the page shows and reads these letters)")
            if any(not o.get("texte") for o in opts):
                errors.append(f"{where}: an option has no texte")
            if kind == "choix" and sum(bool(o.get("reco")) for o in opts) > 1:
                errors.append(f"{where}: only one reco in a single choice (choix)")
            valides = {k for k in keys if isinstance(k, str)}
            check_prediction(q, where, kind, valides, errors)
            if kind == "choix" and q.get("delegable") is not False:
                valides = valides | {"toi"}
            if isinstance(qid, str):
                avant[qid] = (kind, valides)
        elif "prediction" in q:
            errors.append(f"{where}: no prediction on a texte question")

    msgs = data.get("messages") or []
    if not isinstance(msgs, list):
        errors.append("messages: must be a list")
        msgs = []
    seen_m = set()
    for i, m in enumerate(msgs, 1):
        if not isinstance(m, dict):
            errors.append(f"message {i}: must be an object {{\"id\", \"pour\", \"texte\", \"format\"}}")
            continue
        where = f"message {i} ({m.get('id', 'no id')})"
        mid = m.get("id")
        if not isinstance(mid, str) or not SEGMENT.match(mid):
            errors.append(f"{where}: id missing or invalid")
        elif mid in seen_m:
            errors.append(f"{where}: duplicate id")
        seen_m.add(mid)
        if not m.get("pour"):
            errors.append(f"{where}: recipient (pour) missing")
        if not m.get("texte"):
            errors.append(f"{where}: texte missing")
        fmt = m.setdefault("format", "texte")
        if fmt not in FORMATS:
            errors.append(f"{where}: format {fmt!r}, expected one of {', '.join(FORMATS)}")
        lien = m.get("lien")
        if lien is not None and not (isinstance(lien, str) and re.match(r"^https?://", lien)):
            errors.append(f"{where}: lien must be an http(s) link")

    rec = data.get("recadre")
    if rec is not None and not (isinstance(rec, dict) and isinstance(rec.get("le"), str) and rec["le"]
                                and isinstance(rec.get("resume"), str) and rec["resume"]):
        errors.append("recadre: must be {\"le\": <le from the request, copied as is>, \"resume\": <one or two sentences>}")

    # Next round after "Go deeper": where it comes from, in one line.
    prec = data.get("precedent")
    if prec is not None:
        if not (isinstance(prec, dict) and isinstance(prec.get("tour"), str) and SEGMENT.match(prec["tour"])
                and isinstance(prec.get("resume"), str) and prec["resume"].strip()):
            errors.append("precedent: must be {\"tour\": \"t1\", \"resume\": <what the previous round settled, one sentence>}")
        elif prec["tour"] == tour:
            errors.append(f"precedent: the previous round ({prec['tour']}) must differ from the published one; change \"tour\" (t2, t3...)")
    return errors


# ---------- Languages ----------

LANGUES = Path(__file__).resolve().parent / "languages"
LANGUE_DEF = "fr"
MARQUEUR = re.compile(r"\{\{([a-z0-9_]+)\}\}")


def langues_livrees():
    return sorted(x.stem for x in LANGUES.glob("*.json"))


def charger_langue(code):
    """Texts of a language: page (template markers), build (what build.py writes), themes (descriptions in the preview).
    Every language has exactly the keys of the default one: a forgotten key would break the page silently."""
    def lire(c):
        try:
            return json.loads((LANGUES / f"{c}.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            sys.exit(f"quizz: languages/{c}.json unreadable ({e})")
    t = lire(code)
    if code != LANGUE_DEF:
        ref = lire(LANGUE_DEF)
        for part in ("page", "build"):
            manque, trop = set(ref[part]) - set(t.get(part, {})), set(t.get(part, {})) - set(ref[part])
            if manque or trop:
                sys.exit(f"quizz: languages/{code}.json, {part}: "
                         + "; ".join(x for x in (f"missing keys {', '.join(sorted(manque))}" if manque else "",
                                                 f"extra keys {', '.join(sorted(trop))}" if trop else "") if x))
    return t


def remplir_textes(texte, t):
    """Puts the language's texts in place of the {{key}} markers (page and build merged)."""
    textes = dict(t["page"], **t["build"])

    def un(m):
        if m.group(1) not in textes:
            sys.exit(f"quizz: template marker {{{{{m.group(1)}}}}} missing from languages/*.json")
        return textes[m.group(1)]
    return MARQUEUR.sub(un, texte)


# ---------- Themes ----------

ICI = Path(__file__).resolve().parent
THEMES = ICI / "themes"
THEME_DEF = "bubble"  # when nothing is chosen, or when the personal theme is unreadable
BASE_DEF = "ardoise"  # base of a theme that names none: without a material, it adds nothing the theme did not ask for
ALIAS = {"homie": "bubble"}  # former names of built-in themes, accepted wherever a name is
THEME_PERSO = Path("~/.claude/quizz-theme.json").expanduser()
# Created after the first tip about themes: it never comes back.
ASTUCE_THEME = Path("~/.claude/.quizz-astuce-theme").expanduser()
MODES = ("sombre", "clair")

# Theme role -> template CSS variable, in the order the template used to declare them.
ROLES = {
    "fond": "--bg", "surface": "--surface", "surface-2": "--surface-2", "champ": "--field", "ligne": "--line",
    "controle": "--control", "texte": "--text", "texte-2": "--text-2", "discret": "--muted",
    "accent": "--accent", "accent-hi": "--accent-hi",
    "reco": "--sun", "ecart": "--rasp", "toi": "--lilac", "fait": "--sky",
    "sur-accent": "--on-ink", "focus": "--focus", "voile": "--voile", "sur-encre": "--on-state",
}
ENCRES = ("reco", "ecart", "toi", "fait")
# Default state inks, depending on whether the background is dark or light.
ENCRES_DEF = {
    "sombre": {"reco": "#FFC940", "ecart": "#FF5A88", "toi": "#C9B8F6", "fait": "#8EC7FF"},
    "clair": {"reco": "#946200", "ecart": "#c42a5c", "toi": "#6a4cc4", "fait": "#1f68b8"},
}
VOILE_ALPHA = {"sombre": ".8", "clair": ".45"}

POLICES = {  # role -> (CSS variable, weights loaded by default, fallback stack)
    "tampons": ("--display", [400], ["Anton", "Bebas Neue", "Oswald", "Impact", "Arial Narrow", "sans-serif"]),
    "titres": ("--title", [400, 500, 600, 700], ["Helvetica Neue", "Arial", "system-ui", "sans-serif"]),
    "texte": ("--sans", [400, 500, 600, 700],
              ["ui-sans-serif", "system-ui", "-apple-system", "Segoe UI", "Roboto", "sans-serif"]),
    "mono": ("--mono", [500, 700], ["ui-monospace", "SFMono-Regular", "Menlo", "Consolas", "monospace"]),
}
GENERIQUES = {"sans-serif", "serif", "monospace", "system-ui", "ui-sans-serif", "ui-monospace", "ui-serif",
              "-apple-system", "Impact", "Arial", "Menlo", "Consolas", "Roboto"}
FAMILLE = re.compile(r"^(?=.{1,60}$)[A-Za-z0-9]+(?: [A-Za-z0-9]+)*$")  # words separated by a single space
DENSITES = {"aere": "1.2", "aéré": "1.2", "normal": "1", "compact": ".85"}
CHAMPS = {"nom", "description", "base", "prefere", "sombre", "clair", "polices", "arrondi", "densite", "matiere"}
HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
HEXA = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

# Material (matiere, optional): sky, glass, border, shadows, shapes and orb, set by the template behind data-matiere.
# Without a "matiere" field, none of this is written to the page: themes without one render as before.
# Color roles specific to the material, in the modes: CSS variable, and whether the value can be translucent (#rrggbbaa).
ROLES_MATIERE = {
    "teinte": ("--teinte", False), "sur-teinte": ("--sur-teinte", False),
    "verre": ("--verre", True), "verre-fort": ("--verre-fort", True),
    "remplissage": ("--remplissage", True), "remplissage-survol": ("--remplissage-survol", True),
    "bord": ("--bord", True), "ombre": ("--ombre", False),
}
CHAMPS_MATIERE = {"ciel", "flou", "saturation", "bord", "formes", "orbe", "arrondis"}
ARRONDIS = {"panneau": 30, "carte": 22, "champ": 16, "bouton": 999}
MATIERE_DEF = {"ciel": {"clair": 55, "sombre": 34}, "flou": 16, "saturation": 140, "bord": 2, "formes": False,
               "orbe": False, "arrondis": dict(ARRONDIS)}
OMBRES = {"clair": (.07, .10, .16), "sombre": (.22, .30, .42)}  # resting, glass, overlay


def rgb(c):
    c = c.lstrip("#")
    if len(c) == 3:
        c = "".join(x * 2 for x in c)
    return tuple(int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))


def alpha(c):
    """Opacity of a #rrggbbaa color (1 for #rgb and #rrggbb)."""
    c = c.lstrip("#")
    return int(c[6:8], 16) / 255 if len(c) == 8 else 1.0


def avec_alpha(c, a):
    return hexa(rgb(c)) + f"{round(max(0, min(1, a)) * 255):02x}"


def sur(dessus, dessous):
    """Color seen when a translucent layer (#rrggbbaa) sits on an opaque background."""
    return mix(dessous, hexa(rgb(dessus)), alpha(dessus))


def hexa(t):
    return "#" + "".join(f"{round(max(0, min(1, x)) * 255):02x}" for x in t)


def lum(c):
    def lin(x):
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(x) for x in rgb(c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def mix(a, b, t):
    """From a to b, by t (0: a, 1: b), in sRGB."""
    return hexa(tuple(x + (y - x) * t for x, y in zip(rgb(a), rgb(b))))


def classe(fond):
    return "clair" if lum(fond) > 0.18 else "sombre"


def tenue(c, contraintes):
    """Worst contrast / minimum ratio of c over its constraints [(color, min)]: 1 or more, everything holds."""
    return min(contraste(c, f) / m for f, m in contraintes)


def corriger(c, contraintes):
    """Moves the lightness of c (hue and saturation kept) just enough to meet every constraint
    [(color, min)]. If neither direction gets there (light and dark colors mixed), keeps the best compromise."""
    if tenue(c, contraintes) >= 1:
        return c
    h, l, s = colorsys.rgb_to_hls(*rgb(c))
    meilleur, score, ecart_l = c, tenue(c, contraintes), 1
    for sens in (1, -1):
        for i in range(1, 501):
            nl = min(1, max(0, l + sens * i * 0.002))
            x = hexa(colorsys.hls_to_rgb(h, nl, s))
            p = tenue(x, contraintes)
            if p >= 1:
                if score < 1 or abs(nl - l) < ecart_l:
                    meilleur, score, ecart_l = x, p, abs(nl - l)
                break
            if score < 1 and p > score:
                meilleur, score, ecart_l = x, p, abs(nl - l)
            if nl in (0, 1):
                break
    return meilleur


def derive(role, p, cl):
    """Value of a missing role, drawn from the mode's roles already known (cl: class of the background)."""
    f, t, a = p["fond"], p.get("texte"), p.get("accent")
    sombre = cl == "sombre"
    if role == "texte":
        return mix(f, "#ffffff", .9) if sombre else mix(f, "#000000", .88)
    if role == "surface":
        return mix(f, t, .035) if sombre else mix(f, "#ffffff", .65)
    if role == "surface-2":
        return mix(f, t, .07) if sombre else mix(f, t, .05)
    if role == "champ":
        return mix(f, "#000000", .25) if sombre else mix(f, "#ffffff", .8)
    if role == "ligne":
        return corriger(mix(f, t, .12) if sombre else mix(f, t, .14), [(f, 1.25)])  # a rule line that can be seen
    if role == "controle":
        return mix(f, t, .42) if sombre else mix(f, t, .48)
    # Secondary and muted text: a mix, then enough contrast for small text, below that of the main text
    # to keep the hierarchy (texte-2 around 80% of the text's contrast, discret at the 4.5 floor).
    fonds = [f, p["surface"], p["surface-2"]]
    if role == "texte-2":
        cible = max(4.5, min(6, .8 * min(contraste(t, x) for x in fonds)))
        return corriger(mix(f, t, .75) if sombre else mix(f, t, .8), [(x, cible) for x in fonds])
    if role == "discret":
        return corriger(mix(f, t, .58) if sombre else mix(f, t, .64), [(x, 4.5) for x in fonds])
    if role == "accent":
        return "#6fcf7c" if sombre else "#1f7a35"
    if role == "accent-hi":
        return mix(a, "#ffffff", .22) if sombre else mix(a, "#000000", .16)
    if role == "focus":
        return a
    if role == "sur-accent":
        fonce = min((f, t, p["surface"]), key=lum)
        pale = max((f, t, p["surface"]), key=lum)
        return max((fonce, pale), key=lambda x: contraste(x, a))
    if role == "sur-encre":
        encres = [p[e] for e in ENCRES] + [p["texte-2"]]
        return max((f, t), key=lambda x: min(contraste(x, e) for e in encres))
    if role in ENCRES:
        return ENCRES_DEF[cl][role]
    if role == "voile":
        return mix(f, "#000000", .5) if sombre else t
    raise KeyError(role)


# Where each derived role comes from: if one of its sources changed from the base, it is recomputed.
SOURCES = {
    "fond": (), "texte": (), "accent": (), "surface": ("fond", "texte"), "surface-2": ("fond", "texte"),
    "champ": ("fond",), "ligne": ("fond", "texte"), "controle": ("fond", "texte"), "texte-2": ("fond", "texte"),
    "discret": ("fond", "texte"), "accent-hi": ("accent",), "focus": ("accent",),
    "sur-accent": ("accent", "fond", "texte", "surface"), "reco": (), "ecart": (), "toi": (), "fait": (),
    "voile": ("fond", "texte"), "sur-encre": ("fond", "texte", "texte-2") + ENCRES,
}


def resoudre_mode(donne, base, defaut_fond, nom, mode, notes):
    """Full palette of a mode: what the theme gives, the rest from the base (same mode, same background lightness)
    except what depends on a changed role, which is then recomputed by mixing. The text and the accent, from which almost
    everything derives, are made readable on the background before deriving: roles drawn from them use corrected values."""
    p = {"fond": donne.get("fond") or (base or {}).get("fond") or defaut_fond}
    cl = classe(p["fond"])
    if base and classe(base["fond"]) != cl:
        base = None  # the background changes lightness: nothing from the base holds, everything is derived
    change = {r for r in donne if not base or donne[r].lower() != base[r].lower()}
    # A text corrected to barely 4.5 would leave no room for the secondary text derived from it: 7 in that case.
    sources = {"texte": 4.5 if "texte-2" in donne else 7, "accent": 4.5}
    for role in SOURCES:
        if role in donne:
            p[role] = donne[role]
        elif base and not any(s in change for s in SOURCES[role]):
            p[role] = base[role]
        else:
            if role != "fond":
                p[role] = derive(role, p, cl)
            change.add(role)
        if role in sources:
            avant = p[role]
            p[role] = corriger(avant, [(p["fond"], sources[role])])
            if p[role] != avant:
                noter(notes, nom, mode, p, role, avant, p[role], [("fond", sources[role])])
                change.add(role)
    return p


# Readability requirements, applied in order (a corrected color is used for the next ones). What is used for small
# text (texte, texte-2, discret, accent of the eyebrow and links) holds 4.5; borders and controls, 3.
EXIGENCES = [
    ("texte", ("fond", "surface", "surface-2"), 4.5),
    ("texte-2", ("fond", "surface", "surface-2"), 4.5),
    ("discret", ("fond", "surface", "surface-2"), 4.5),
    ("controle", ("surface",), 3),
    ("accent", ("fond", "surface", "surface-2"), 4.5),
    ("focus", ("fond", "surface"), 3),
    ("sur-accent", ("accent",), 4.5),
    ("accent-hi", ("sur-accent",), 4.5),
]
NOMS_FOND = {"fond": "the background", "surface": "the surface", "surface-2": "surface 2"}
PROCHES = {"accent": "the accent", "sur-accent": "the button text (sur-accent)",
           "sur-encre": "the letters set on the inks (sur-encre)", "texte-2": "the secondary text",
           "reco": "the reco ink", "ecart": "the ecart ink", "toi": "the toi ink", "fait": "the fait ink"}


def noter(notes, nom, mode, p, role, avant, apres, contraintes, verbe="corrected to", apres_p=None):
    """One line per correction; contraintes: [(role of p, min)], the worst one before gives the reason. apres_p: the
    palette in which to judge the new value, when its neighbors moved with it."""
    def rapport(c, x, q=p):
        return contraste(x, q[c[0]]) / c[1]
    pire = min(contraintes, key=lambda c: rapport(c, avant))[0]
    if pire in PROCHES:
        quoi = f"too close to {PROCHES[pire]}"
    else:
        quoi = ("too pale on " if classe(p[pire]) == "clair" else "too dark on ") + NOMS_FOND.get(pire, pire)
    note = f"theme {nom}, mode {mode}: {role} {avant} {quoi}, {verbe} {apres}"
    q = apres_p or p
    f, m = min(contraintes, key=lambda c: rapport(c, apres, q))
    if contraste(apres, q[f]) < m:
        note += f" (best possible, contrast {contraste(apres, q[f]):.1f}, target {m})"
    notes.append(note)


def encres_lisibles(p, nom, mode, notes, q=None, extra=()):
    """State inks and sur-encre, the letters set on them (checked keys, badges, counters of the summary).
    Each ink holds 4.5 on the background and surfaces (stamps, small text tags, rail) and 4.5 against sur-encre;
    sur-encre also holds 4.5 against texte-2 (the summary's "empty" counter). The theme's sur-encre is kept if
    the inks can move away from it; otherwise the end (background, text, black, white) that holds while touching the
    fewest inks; otherwise the best compromise. q, extra: with a material, the named backgrounds (glass, fill) as well."""
    q = q or p

    def contraintes(s):
        return [(p["fond"], 4.5), (p["surface"], 4.5), (p["surface-2"], 4.5), (s, 4.5)] + [(q[f], 4.5) for f in extra]

    def essai(s):
        enc = {e: corriger(p[e], contraintes(s)) for e in ENCRES}
        score = min([tenue(s, [(p["texte-2"], 4.5)])] + [tenue(enc[e], contraintes(s)) for e in ENCRES])
        return score, sum(enc[e] != p[e] for e in ENCRES), enc

    orig = p["sur-encre"]
    essais = [(orig,) + essai(orig)]
    autres = [x for x in dict.fromkeys((p["fond"], p["texte"], "#000000", "#ffffff")) if x.lower() != orig.lower()]
    tiennent = [(s,) + essai(s) for s in autres]
    essais += sorted((e for e in tiennent if e[1] >= 1), key=lambda e: e[2]) + [e for e in tiennent if e[1] < 1]
    s, _, _, enc = next((e for e in essais if e[1] >= 1), max(essais, key=lambda e: e[1]))
    if s != orig:
        noter(notes, nom, mode, p, "sur-encre", orig, s, [("texte-2", 4.5)] + [(e, 4.5) for e in ENCRES],
              verbe="replaced by", apres_p=dict(p, **enc))
    p["sur-encre"] = q["sur-encre"] = s
    for e in ENCRES:
        if enc[e] != p[e]:
            noter(notes, nom, mode, q, e, p[e], enc[e], [("fond", 4.5), ("surface", 4.5), ("surface-2", 4.5),
                                                          ("sur-encre", 4.5)] + [(f, 4.5) for f in extra])
            p[e] = q[e] = enc[e]


def lisible(p, nom, mode, notes, mat=None):
    """With a material, text is also read on what is behind it. The template sets everything on glass (rail,
    header, questions, summary) except group titles, in texte: only that one is also judged on the bare sky and
    shapes; all are judged on the glass and the fill laid over them, and the text on the soft tints (chips)."""
    q, ex, panneaux = p, {}, []
    if mat:
        d = derives_matiere(p, mat)
        dessous, pan = fonds_matiere(p, mat, d)
        douces = {"the soft tint": d["teinte-douce"], "the medium tint": d["teinte-moyenne"]}
        douces.update({f"the soft {e} ink": d[f"{e}-doux"] for e in ENCRES})
        q = dict(p, **dessous, **pan, **douces)
        panneaux = list(pan)
        ex = {"texte": list(dessous) + panneaux + list(douces), "texte-2": panneaux, "discret": panneaux,
              "accent": panneaux, "controle": panneaux, "focus": panneaux}
    for role, fonds, mini in EXIGENCES:
        fonds = tuple(fonds) + tuple(ex.get(role, ()))
        avant = q[role]
        apres = corriger(avant, [(q[f], mini) for f in fonds])
        if apres != avant:
            noter(notes, nom, mode, q, role, avant, apres, [(f, mini) for f in fonds])
            p[role] = q[role] = apres
    if mat:
        avant = p["sur-teinte"]
        apres = corriger(avant, [(p["teinte"], 4.5)])
        if apres != avant:
            noter(notes, nom, mode, p, "sur-teinte", avant, apres, [("teinte", 4.5)])
            p["sur-teinte"] = apres
    encres_lisibles(p, nom, mode, notes, q, panneaux)
    return p


# ---------- Material ----------

def lire_matiere(t, b):
    """The theme's material: the base's, adjusted field by field; "matiere": null removes it."""
    if "matiere" in t and t["matiere"] is None:
        return None
    m = t.get("matiere")
    if m is None:
        return b.get("matiere")
    out = json.loads(json.dumps(b.get("matiere") or MATIERE_DEF))
    for k, v in m.items():
        if k == "ciel":
            out["ciel"] = dict(out["ciel"], **v) if isinstance(v, dict) else {"clair": v, "sombre": v}
        elif k == "arrondis":
            out["arrondis"] = dict(out["arrondis"], **v)
        elif k == "formes":
            out["formes"] = ({"seconde": None} if v is True else dict(v) if isinstance(v, dict) else False)
        else:
            out[k] = v
    return out


def verifier_matiere(m):
    if m is None:
        return []
    if not isinstance(m, dict):
        return ["matiere: must be an object {\"ciel\": 55, \"flou\": 16, ...}, or null to remove the base's"]
    err = []

    def nombre(v, lo, hi):
        return not isinstance(v, bool) and isinstance(v, (int, float)) and lo <= v <= hi
    inconnus = set(m) - CHAMPS_MATIERE
    if inconnus:
        err.append(f"matiere: unknown field(s): {', '.join(sorted(inconnus))} "
                   f"(expected: {', '.join(sorted(CHAMPS_MATIERE))})")
    c = m.get("ciel")
    if c is not None and not (nombre(c, 0, 100) or (isinstance(c, dict) and c and set(c) <= set(MODES)
                                                    and all(nombre(x, 0, 100) for x in c.values()))):
        err.append("matiere.ciel: must be the share of tint at the top of the page, from 0 to 100 (%), or {\"clair\": 55, \"sombre\": 34}")
    for k, lo, hi, quoi in (("flou", 0, 40, "px"), ("saturation", 100, 200, "%"), ("bord", 0, 4, "px")):
        if k in m and not nombre(m[k], lo, hi):
            err.append(f"matiere.{k}: must be a number from {lo} to {hi} ({quoi})")
    f = m.get("formes")
    if f is not None and not isinstance(f, bool):
        if not (isinstance(f, dict) and set(f) <= {"seconde"} and (f.get("seconde") is None or (
                isinstance(f["seconde"], str) and HEX.match(f["seconde"])))):
            err.append("matiere.formes: must be true, false, or {\"seconde\": \"#rrggbb\"} (color of the second shape)")
    if "orbe" in m and not isinstance(m["orbe"], bool):
        err.append("matiere.orbe: must be true or false")
    a = m.get("arrondis")
    if a is not None:
        if not isinstance(a, dict):
            err.append("matiere.arrondis: must be an object {\"panneau\": 30, \"carte\": 22, \"champ\": 16, \"bouton\": 999}")
        else:
            for k, v in a.items():
                if k not in ARRONDIS:
                    err.append(f"matiere.arrondis.{k}: unknown level (expected: {', '.join(ARRONDIS)})")
                elif not nombre(v, 0, 999 if k == "bouton" else 40):
                    err.append(f"matiere.arrondis.{k}: must be a number from 0 to {999 if k == 'bouton' else 40} (px)")
    return err


# Where each derived material role comes from: recomputed if one of its sources changes from the base.
SOURCES_MATIERE = {"teinte": ("accent",), "sur-teinte": ("teinte", "fond", "texte"), "verre": ("fond", "texte"),
                   "verre-fort": ("verre",), "remplissage": ("fond", "texte"), "remplissage-survol": ("remplissage",),
                   "bord": ("fond",), "ombre": ("fond", "texte")}


def derive_matiere(role, p, cl):
    sombre = cl == "sombre"
    f, t = p["fond"], p["texte"]
    if role == "teinte":
        return p["accent"]
    if role == "sur-teinte":
        fonce, pale = min((f, t), key=lum), max((f, t), key=lum)
        return max((fonce, pale), key=lambda x: contraste(x, p["teinte"]))
    if role == "verre":
        return avec_alpha(mix(f, t, .12), .62) if sombre else "#ffffffa8"
    if role == "verre-fort":
        return avec_alpha(p["verre"], alpha(p["verre"]) + (.28 if sombre else .2))
    if role == "remplissage":
        return avec_alpha(mix(f, t, .17), .62) if sombre else "#ffffffb8"
    if role == "remplissage-survol":
        return avec_alpha(p["remplissage"], alpha(p["remplissage"]) + .18)
    if role == "bord":
        return "#ffffff29" if sombre else "#ffffff"
    if role == "ombre":
        return "#000000" if sombre else t
    raise KeyError(role)


def resoudre_matiere(donne, base, p, avant):
    """Material roles of a mode: given, else taken from the base (same background lightness, unchanged sources),
    else derived. avant: the mode's base palette, to know which ordinary roles changed."""
    cl = classe(p["fond"])
    if base and classe(base["fond"]) != cl:
        base = None
    change = {r for r in p if not avant or r not in avant or p[r].lower() != avant[r].lower()}
    for role in ROLES_MATIERE:
        if role in donne:
            p[role] = donne[role]
            change.add(role)
        elif base and role in base and not any(s in change for s in SOURCES_MATIERE[role]):
            p[role] = base[role]
        else:
            p[role] = derive_matiere(role, p, cl)
            change.add(role)
    return p


def derives_matiere(p, mat):
    """Computed values of a mode: mixed tints (with white in light mode, with surface-2 in dark mode),
    sky color at the top of the page, background shapes."""
    sombre = classe(p["fond"]) == "sombre"
    t = p["teinte"]
    melange = p["surface-2"] if sombre else "#ffffff"
    douce, moyenne = (.30, .40) if sombre else (.26, .55)
    part = mat["ciel"]["sombre" if sombre else "clair"] / 100
    d = {"teinte-douce": mix(melange, t, douce), "teinte-moyenne": mix(melange, t, moyenne),
         "teinte-bord": mix("#ffffff", t, .7), "teinte-survol": mix("#ffffff", t, .88),
         "ciel": mix(p["fond"] if sombre else "#ffffff", t, part), "melange": melange}
    # State inks in a soft version (background of chips and chosen options): in light mode, the same hue, very light
    # (a mix with white would dull an ink darkened for reading); in dark mode, mixed into the background like the rest.
    for e in ENCRES:
        if sombre:
            d[f"{e}-doux"] = mix(melange, p[e], .28)
        else:
            h, _, sat = colorsys.rgb_to_hls(*rgb(p[e]))
            d[f"{e}-doux"] = hexa(colorsys.hls_to_rgb(h, .9, sat))
    if mat["formes"]:
        d["forme-1"] = mix("#ffffff", t, .48)
        d["forme-2"] = mix("#ffffff", mat["formes"].get("seconde") or t, .38)
        d["formes-op"] = .32 if sombre else 1
    return d


def fonds_matiere(p, mat, d):
    """What text can sit on, as opaque colors: (what is underneath, panels), each {name: color}."""
    dessous = {"the background": p["fond"], "the sky": d["ciel"]}
    if mat["formes"]:
        for i in (1, 2):
            for k in ("the background", "the sky"):
                dessous[f"shape {i} on {k}"] = mix(dessous[k], d[f"forme-{i}"], d["formes-op"])
    panneaux = {}
    for k, u in dessous.items():
        v = sur(p["verre"], u)
        panneaux[f"the glass on {k}"] = v
        panneaux[f"the fill on the glass on {k}"] = sur(p["remplissage"], v)
    return dessous, panneaux


def lire_theme(ref, depuis, notes, chaine=()):
    """Loads a theme (built-in name or path) and its chain of bases. Returns (name, merged raw data, palettes).

    Modes: those the theme gives; if it gives none, those of its base. With an explicit base ("base"), the
    base's modes it does not mention are taken too (adjusting papier's dark mode keeps its light one);
    "clair": null or "sombre": null removes one."""
    if not isinstance(ref, str) or not ref.strip():
        sys.exit("quizz: empty theme")
    ref = ALIAS.get(ref.lower(), ref)
    livre = THEMES / f"{ref}.json"
    if "/" not in ref and not ref.endswith(".json") and livre.is_file():
        chemin = livre
    else:
        chemin = Path(ref).expanduser()
        if not chemin.is_absolute() and depuis is not None and (depuis / chemin).is_file():
            chemin = depuis / chemin
        if not chemin.is_file():
            noms = ", ".join(sorted(x.stem for x in THEMES.glob("*.json")))
            sys.exit(f"quizz: theme not found: {ref} (built-in themes: {noms})")
    chemin = chemin.resolve()
    if chemin in chaine:
        sys.exit(f"quizz: theme {ref}: the bases go round in circles")
    try:
        t = json.loads(chemin.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        sys.exit(f"quizz: theme {chemin}: invalid UTF-8 JSON ({e})")
    except OSError as e:
        sys.exit(f"quizz: theme {chemin} unreadable ({e})")
    nom = t.get("nom") if isinstance(t, dict) and isinstance(t.get("nom"), str) else chemin.stem
    err = verifier_theme(t, nom)
    if err:
        sys.exit(f"quizz: invalid theme {nom}\n  " + "\n  ".join(err))

    base_ref = t.get("base", BASE_DEF if chemin != (THEMES / f"{BASE_DEF}.json").resolve() else None)
    if base_ref:
        _, b, bpal = lire_theme(base_ref, chemin.parent, notes, chaine + (chemin,))
        if base_ref.lower() in ALIAS and nom.lower() == base_ref.lower():
            nom = b["nom"]  # setting from before the renaming ({"nom": "Homie", "base": "homie"}): the current name
    else:
        b, bpal = {"nom": "", "polices": {}, "arrondi": 12, "densite": "normal", "prefere": "sombre", "matiere": None}, {}

    polices = dict(b["polices"])
    for role, v in (t.get("polices") or {}).items():
        polices[role] = v
    fus = {"nom": nom, "description": t.get("description", ""), "polices": polices,
           "arrondi": t.get("arrondi", b["arrondi"]), "densite": t.get("densite", b["densite"]),
           "matiere": lire_matiere(t, b)}
    donnes = [m for m in MODES if t.get(m) is not None]
    herite = "base" in t or not donnes
    repris = [m for m in MODES if m not in t and m in bpal and herite]
    modes = [m for m in MODES if m in donnes or m in repris]
    if not modes:
        sys.exit(f"quizz: theme {nom}: no mode, neither sombre nor clair (neither given nor taken from its base)")
    fus["repris"] = [m for m in repris if donnes]  # modes taken as is from the base alongside the theme's own
    fus["base"] = b["nom"]
    pal = {}
    for m in modes:
        defaut_fond = "#131518" if m == "sombre" else "#f4f5f6"
        donne = t.get(m) or {}
        pal[m] = resoudre_mode({r: v for r, v in donne.items() if r in ROLES}, bpal.get(m), defaut_fond, nom, m, notes)
        if fus["matiere"]:
            avant = {r: v for r, v in (bpal.get(m) or {}).items() if r in ROLES} or None
            resoudre_matiere({r: v for r, v in donne.items() if r in ROLES_MATIERE}, bpal.get(m), pal[m], avant)
    pref = t.get("prefere", b.get("prefere"))
    fus["prefere"] = pref if pref in modes else modes[0]
    return nom, fus, pal


def verifier_theme(t, nom):
    if not isinstance(t, dict):
        return ["must be a JSON object"]
    err = []
    inconnus = set(t) - CHAMPS
    if inconnus:
        err.append(f"unknown field(s): {', '.join(sorted(inconnus))} (expected: {', '.join(sorted(CHAMPS))})")
    for k in ("nom", "description", "base"):
        if k in t and not isinstance(t[k], str):
            err.append(f"{k}: must be text")
    if "prefere" in t and t["prefere"] not in MODES:
        err.append("prefere: must be sombre or clair")
    if isinstance(t.get("base"), str) and not t["base"].strip():
        err.append("base: must be the name of a built-in theme or the path to a theme file")
    for m in MODES:
        if m not in t or t[m] is None:
            continue
        if not isinstance(t[m], dict):
            err.append(f"{m}: must be an object {{\"fond\": \"#...\", ...}}, or null to remove this mode of the base")
            continue
        for r, v in t[m].items():
            if r not in ROLES and r not in ROLES_MATIERE:
                err.append(f"{m}.{r}: unknown role (roles: {', '.join(ROLES)}; with a matiere: "
                           f"{', '.join(ROLES_MATIERE)})")
            elif r in ROLES_MATIERE and ROLES_MATIERE[r][1]:
                if not isinstance(v, str) or not HEXA.match(v):
                    err.append(f"{m}.{r}: must be a #rgb, #rrggbb or #rrggbbaa (translucent) color")
            elif not isinstance(v, str) or not HEX.match(v):
                err.append(f"{m}.{r}: must be a #rgb or #rrggbb color")
    pol = t.get("polices")
    if pol is not None:
        if not isinstance(pol, dict):
            err.append("polices: must be an object {\"titres\": \"Family\", ...}")
        else:
            for r, v in pol.items():
                fam = v.get("famille") if isinstance(v, dict) else v
                gr = v.get("graisses") if isinstance(v, dict) else None
                if r not in POLICES:
                    err.append(f"polices.{r}: unknown role (expected: {', '.join(POLICES)})")
                elif not isinstance(fam, str) or not FAMILLE.match(fam):
                    err.append(f"polices.{r}: must be a Google Fonts family name (words of letters and digits, "
                               "separated by a single space)")
                elif gr is not None and not (isinstance(gr, list) and gr and all(
                        isinstance(g, int) and not isinstance(g, bool) and 100 <= g <= 900 and g % 100 == 0 for g in gr)):
                    err.append(f"polices.{r}.graisses: must be a list of weights (100 to 900)")
    a = t.get("arrondi")
    if a is not None and (isinstance(a, bool) or not isinstance(a, (int, float)) or not 0 <= a <= 24):
        err.append("arrondi: must be a number from 0 to 24 (px)")
    if "densite" in t and not (isinstance(t["densite"], str) and t["densite"] in DENSITES):
        err.append(f"densite: must be one of {', '.join(DENSITES)}")
    err += verifier_matiere(t.get("matiere"))
    return err


def famille(v):
    return v["famille"] if isinstance(v, dict) else v


def variables_polices(th):
    lignes = []
    for role, (var, _, secours) in POLICES.items():
        fam = famille(th["polices"][role]) if role in th["polices"] else None
        pile = ([fam] if fam else []) + [x for x in secours if x != fam]
        lignes.append(f"  {var}: " + ", ".join(x if x in GENERIQUES else f'"{x}"' for x in pile) + ";")
    a = th["arrondi"]
    lignes.append(f"  --r: {int(a) if a == int(a) else a}px;")
    lignes.append(f"  --d: {DENSITES[th['densite']]};")
    return lignes


def liens_polices(themes):
    """One Google Fonts stylesheet per family (weights merged): a missing weight only takes down its own;
    if Google refuses the weights, the link falls back to the regular weight."""
    fams = {}
    for th in themes:
        for role, v in th["polices"].items():
            g = (v.get("graisses") if isinstance(v, dict) else None) or POLICES[role][1]
            fams.setdefault(famille(v), set()).update(g)
    liens = []
    for fam, gr in fams.items():
        q = fam.replace(" ", "+") + ("" if gr == {400} else ":wght@" + ";".join(str(g) for g in sorted(gr)))
        liens.append(f'<link href="https://fonts.googleapis.com/css2?family={q}&amp;display=swap" rel="stylesheet" '
                     "onerror=\"this.onerror=null;this.href=this.href.replace(/:wght@[^&amp;]*/,'')\">")
    return "\n".join(liens)


def variables_couleurs(p, mode, indent):
    out = [f"{indent}color-scheme: {'dark' if mode == 'sombre' else 'light'};"]
    for role, var in ROLES.items():
        v = p[role]
        if role == "voile":
            r, g, b = (round(x * 255) for x in rgb(v))
            v = f"rgba({r}, {g}, {b}, {VOILE_ALPHA[classe(p['fond'])]})"
        out.append(f"{indent}{var}: {v};")
    return out


def css_rgba(c):
    if alpha(c) >= 1:
        return hexa(rgb(c))
    r, g, b = (round(x * 255) for x in rgb(c))
    return f"rgba({r}, {g}, {b}, {round(alpha(c), 2):g})"


def variables_matiere_theme(th):
    """What does not change from one mode to the other: blur, saturation, border width, radii per level."""
    m = th.get("matiere")
    if not m:
        return []
    def px(v):
        return f"{int(v) if v == int(v) else v}px"
    lignes = [f"  --flou: {px(m['flou'])};", f"  --sat: {m['saturation']:g}%;", f"  --bord-l: {px(m['bord'])};"]
    lignes += [f"  --r-{k}: {px(v)};" for k, v in m["arrondis"].items()]
    return lignes


def variables_matiere(p, mat, indent):
    if not mat:
        return []
    d = derives_matiere(p, mat)
    out = [f"{indent}{var}: {css_rgba(p[r])};" for r, (var, _) in ROLES_MATIERE.items() if r != "ombre"]
    out += [f"{indent}--{k}: {d[k]};" for k in ("teinte-douce", "teinte-moyenne", "teinte-bord", "teinte-survol",
                                                "ciel", "melange")]
    out += [f"{indent}--{ROLES[e][2:]}-doux: {d[e + '-doux']};" for e in ENCRES]
    r, g, b = (round(x * 255) for x in rgb(p["ombre"]))
    for i, (geo, a) in enumerate(zip(("0 6px 16px", "0 12px 28px", "0 22px 50px"),
                                     OMBRES[classe(p["fond"])]), 1):
        out.append(f"{indent}--ombre-{i}: {geo} rgba({r}, {g}, {b}, {a:g});")
    if mat["formes"]:
        out += [f"{indent}--forme-1: {d['forme-1']};", f"{indent}--forme-2: {d['forme-2']};",
                f"{indent}--formes-op: {d['formes-op']:g};"]
    return out


def attribut_matiere(th):
    """The attribute build.py sets on the page (__MATIERE__): empty without a material, the page stays as before."""
    m = th.get("matiere")
    if not m:
        return ""
    jetons = ["verre"] + (["formes"] if m["formes"] else []) + (["orbe"] if m["orbe"] else [])
    return f' data-matiere="{" ".join(jetons)}"'


def css_theme(th, pal):
    """Theme variables on :root. With two modes, the three-state pattern: the preferred mode as the base, the other
    following prefers-color-scheme unless the viewer forces data-theme, and data-theme wins both ways."""
    pref = th["prefere"]
    mat = th.get("matiere")

    def couleurs(m, indent):
        return variables_couleurs(pal[m], m, indent) + variables_matiere(pal[m], mat, indent)
    lignes = [":root {"] + variables_polices(th) + variables_matiere_theme(th) + couleurs(pref, "  ") + ["}"]
    autres = [m for m in pal if m != pref]
    if autres:
        m = autres[0]
        cs, pref_cs = ("dark", "light") if m == "sombre" else ("light", "dark")
        lignes += [f"@media (prefers-color-scheme: {cs}) {{", f'  :root:not([data-theme="{pref_cs}"]) {{']
        lignes += couleurs(m, "    ") + ["  }", "}", f':root[data-theme="{cs}"] {{']
        lignes += couleurs(m, "  ") + ["}"]
    return "\n".join(lignes)


def charger(ref, depuis):
    notes = []
    nom, th, pal = lire_theme(ref, depuis, notes)
    for m in pal:
        lisible(pal[m], nom, m, notes, th.get("matiere"))
    return th, pal, notes


def choisir_theme(cli, data, src):
    """--theme > the quiz's "theme" field > ~/.claude/quizz-theme.json > THEME_DEF."""
    if cli:
        return cli, Path.cwd(), "--theme option"
    if data.get("theme"):
        return data["theme"], src.parent, "theme field of the quiz"
    if THEME_PERSO.is_file():
        return str(THEME_PERSO), None, "personal theme"
    return THEME_DEF, None, "default"


# ---------- Preview ----------

APERCU_CSS = """
/* Preview page: its own neutral shell; each panel carries the variables of one theme and one mode. */
:root { color-scheme: light; --a-bg: #ebebea; --a-text: #1c1d1f; --a-muted: #5d6066; --a-line: #d2d2cf; }
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) { color-scheme: dark; --a-bg: #0d0d0e; --a-text: #e7e7e5; --a-muted: #9a9ca1; --a-line: #2a2b2e; }
}
:root[data-theme="dark"] { color-scheme: dark; --a-bg: #0d0d0e; --a-text: #e7e7e5; --a-muted: #9a9ca1; --a-line: #2a2b2e; }
body { background: var(--a-bg); color: var(--a-text); font-family: system-ui, -apple-system, "Segoe UI", sans-serif; }
.ap { max-width: 1240px; margin: 0 auto; padding: 40px 0 72px; }
.ap > header h1 { font-family: "Familjen Grotesk", system-ui, sans-serif; font-size: clamp(28px, 3vw, 38px); }
.ap > header p { margin: 10px 0 0; max-width: 40em; color: var(--a-muted); font-size: 16px; }
.ap-th { margin-top: 48px; padding-top: 20px; border-top: 1px solid var(--a-line); }
.ap-th > h2 { margin: 0; font-family: "Familjen Grotesk", system-ui, sans-serif; font-weight: 500; font-size: 26px; line-height: 1.1; }
.ap-th > h2 code { margin-left: 10px; font-family: ui-monospace, Menlo, monospace; font-size: 14px; font-weight: 500; color: var(--a-muted); }
.ap-th > p { margin: 6px 0 16px; max-width: 46em; color: var(--a-muted); font-size: 15px; }
.ap-modes { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 440px), 1fr)); gap: 16px; }
.ap-p {
  background: var(--bg); color: var(--text); font-family: var(--sans); font-size: 16px; line-height: 1.55;
  border: 1px solid var(--line); border-radius: calc(var(--r) * 16 / 12); padding: 18px 22px 22px; min-width: 0;
}
.ap-mode { margin: 0 0 6px; font-family: var(--mono); font-size: 12px; font-weight: 500; color: var(--muted); }
.ap-p .q { scroll-margin: 0; }
.ap-p .q-ctx { font-size: 15px; }
.ap-tags { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-top: 16px; }
.ap-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px; margin-top: 18px; }
.ap-actions .btn-fin { width: auto; padding: 11px 22px; }
.ap-actions .tenir { margin-top: 0; }
@media (max-width: 899px) { .ap { padding-top: 28px; } .ap-p { padding: 14px 14px 18px; } }
/* Theme with a material: the panel carries its sky and shapes, the question becomes a glass panel in it. */
.ap-p[data-matiere~="verre"] {
  position: relative; isolation: isolate; overflow: hidden; border: var(--bord-l) solid var(--bord); border-radius: var(--r-panneau);
  background: linear-gradient(180deg, var(--ciel) 0, var(--bg) 320px);
}
.ap-p[data-matiere~="verre"] .ap-mode { color: var(--text); }
.ap-p[data-matiere~="formes"]::before, .ap-p[data-matiere~="formes"]::after {
  content: ""; position: absolute; z-index: -1; aspect-ratio: 1; border-radius: 50%; filter: blur(2px); opacity: var(--formes-op); pointer-events: none;
}
.ap-p[data-matiere~="formes"]::before { width: 46%; right: -14%; top: 40px; background: var(--forme-1); }
.ap-p[data-matiere~="formes"]::after { width: 34%; left: -12%; top: 58%; background: var(--forme-2); }
"""

APERCU_Q = """<article class="q is-cur" data-type="choix" data-state="reco">
  <div class="q-head">
    <p style="margin:0"><span class="q-num">Q2</span><span class="q-type">{{une_reponse}}</span></p>
    <div class="slot"><span class="stamp" style="--ink: var(--sun); --doux: var(--sun-doux)">{{reco}}</span></div>
  </div>
  <h2 class="q-title">{{apercu_question}}</h2>
  <p class="q-ctx">{{apercu_contexte}}</p>
  <div class="opts has-choice" role="radiogroup">
    <button type="button" class="opt has-reco" role="radio" aria-checked="true" data-state="reco"><span class="key">a</span><span class="otext">{{apercu_option_a}}</span><span class="reco-tag">{{ma_reco}}</span></button>
    <button type="button" class="opt" role="radio" aria-checked="false"><span class="key">b</span><span class="otext">{{apercu_option_b}}</span></button>
    <button type="button" class="opt toi" role="radio" aria-checked="false"><span class="key">c</span><span class="otext">{{a_toi_de_voir}}</span></button>
  </div>
  <div class="field"><span class="field-l">{{une_nuance}} <small>{{facultatif}}</small></span><textarea rows="1" placeholder="{{une_condition_une_precision_ou_rien}}"></textarea></div>
  <div class="ap-tags"><span class="tag" data-state="reco">{{reco}}</span><span class="tag" data-state="ecart">{{ecart}}</span><span class="tag" data-state="toi">{{a_toi}}</span><span class="tag" data-state="fait">{{repondu}}</span></div>
  <div class="ap-actions"><button class="btn-fin" type="button">{{voir_le_bilan}}</button><div class="tenir"><button type="button" class="tn" aria-pressed="true">{{j_y_tiens}}</button><button type="button" class="tn" aria-pressed="false">{{peu_importe}}</button></div></div>
</article>"""


def apercu(out, refs, langue=LANGUE_DEF):
    t = charger_langue(langue)
    q_html = remplir_textes(APERCU_Q, t)
    if not refs:
        ordre = [THEME_DEF, "ardoise", "papier", "cobalt", "signal"]
        refs = sorted((x.stem for x in THEMES.glob("*.json")), key=lambda r: (r not in ordre, ordre.index(r) if r in ordre else 0, r))
    template = (ICI / "template.html").read_text(encoding="utf-8")
    style = template[template.index("<style>") + len("<style>"):template.index("</style>")]
    style = style.replace("__THEME__", "")
    charges, css, corps, toutes = [], [], [], []
    for i, ref in enumerate(refs):
        th, pal, notes = charger(ref, Path.cwd())
        toutes += notes
        charges.append(th)
        modes = [th["prefere"]] + [m for m in pal if m != th["prefere"]]
        panneaux = []
        for m in modes:
            cls = f"th{i}-{m}"
            css.append(f".{cls} {{\n" + "\n".join(variables_polices(th) + variables_matiere_theme(th)
                                                    + variables_couleurs(pal[m], m, "  ")
                                                    + variables_matiere(pal[m], th.get("matiere"), "  ")) + "\n}")
            panneaux.append(f'<div class="ap-p {cls}"{attribut_matiere(th)}><p class="ap-mode">{t["build"]["apercu_mode_" + m]}</p>\n{q_html}\n</div>')
        ref = ALIAS.get(ref.lower(), ref)
        cle = ref if "/" not in ref and not ref.endswith(".json") else Path(ref).name
        description = t["themes"].get(cle, th["description"]) if cle == ref else th["description"]
        desc = f"<p>{html.escape(description)}</p>" if description else "<p></p>"
        corps.append(f'<section class="ap-th"><h2>{html.escape(th["nom"])}<code>{html.escape(cle)}</code></h2>{desc}\n'
                     f'<div class="ap-modes">\n' + "\n".join(panneaux) + "\n</div></section>")
    page = "\n".join([
        "<!doctype html>", f'<html lang="{langue}">', "<head>", '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">', f"<title>{t['build']['apercu_titre']}</title>",
        '<link rel="preconnect" href="https://fonts.googleapis.com">',
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>',
        liens_polices(charges + [{"polices": {"titres": "Familjen Grotesk"}}]),
        "<style>" + style + "\n" + "\n".join(css) + "\n" + APERCU_CSS + "</style>", "</head>", "<body>",
        '<main class="ap">', f"<header><h1>{t['build']['apercu_titre']}</h1>",
        f"<p>{t['build']['apercu_intro']}</p></header>",
        "\n".join(corps), "</main>", "</body>", "</html>", ""])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    for n in toutes:
        print(n)
    print(f"{out}: preview of {len(refs)} theme(s) ({', '.join(t['nom'] for t in charges)})")


def capacites(equipe, images):
    """What the page declares when published. Solo: only the author writes, nothing about who is looking. With others:
    each participant writes their feedback (avis/{self}) and the page reads profiles to put names on it."""
    regles = [{"path": c, "read": "view", "write": "owner"} for c in ("reponses", "messages", "recadrage", "bilan")]
    if equipe:
        regles += [{"path": "avis", "read": "view", "write": "owner"}, {"path": "avis/{self}", "write": "interact"}]
    cap = {"db": {"rules": regles}, "comments": {}, "sample": {"images": True} if images else {}}
    if equipe:
        cap["user"] = {"scopes": ["profile"]}
    return cap


def main():
    args = sys.argv[1:]
    usage = ("usage: python3 build.py questions.json output/index.html [--theme <name|path>]\n"
             "       python3 build.py --apercu output/preview.html [--langue en] [theme ...]")
    if args[:1] == ["--apercu"]:
        langue = LANGUE_DEF
        if "--langue" in args:
            i = args.index("--langue")
            if i + 1 >= len(args) or args[i + 1] not in langues_livrees():
                sys.exit(f"quizz: --langue must be {' or '.join(langues_livrees())}\n{usage}")
            langue = args[i + 1]
            del args[i:i + 2]
        if len(args) < 2:
            sys.exit(usage)
        return apercu(Path(args[1]), args[2:], langue)
    cli = None
    if "--theme" in args:
        i = args.index("--theme")
        if i + 1 >= len(args):
            sys.exit(usage)
        cli = args[i + 1]
        del args[i:i + 2]
    if len(args) != 2:
        sys.exit(usage)
    src, out = Path(args[0]), Path(args[1])
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        sys.exit(f"quizz: {src} is not valid JSON ({e})")

    errors = check(data)
    fichiers = preparer_images(data, src.resolve().parent, errors)
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if "\u2014" in raw:
        errors.append("em dash (U+2014) in the text: replace it with a plain hyphen or rephrase")
    if errors:
        sys.exit("quizz: invalid data\n  " + "\n  ".join(errors))

    ref, depuis, pourquoi = choisir_theme(cli, data, src)
    try:
        th, pal, notes = charger(ref, depuis)
    except SystemExit as e:
        if pourquoi != "personal theme":
            raise
        # The personal file applies to every quiz: broken, it must not block each build.
        print(f"{e.code}\n  {THEME_PERSO} ignored, theme {THEME_DEF} used instead", file=sys.stderr)
        pourquoi = "personal theme unreadable, default used"
        th, pal, notes = charger(THEME_DEF, None)
    langue = data.get("langue", LANGUE_DEF)
    textes = charger_langue(langue)
    # Texts and theme first: the quiz data, inserted afterwards, cannot contain a marker to replace.
    page = remplir_textes((ICI / "template.html").read_text(encoding="utf-8"), textes)
    page = page.replace("__LANG__", "" if langue == LANGUE_DEF else f" document.documentElement.lang = {json.dumps(langue)};", 1)
    page = page.replace("__POLICES__", liens_polices([th]), 1)
    page = page.replace("__THEME__", css_theme(th, pal), 1)
    page = page.replace("__MATIERE__", attribut_matiere(th))
    page = page.replace("__NOM__", html.escape(data["nom"]), 1)
    page = page.replace("__DATA__", raw.replace("<", "\\u003c"), 1)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    # Next to the page: a publishing source must be in the scratchpad or the working folder.
    dest = {}
    for publie, octets in fichiers.items():
        cible = out.resolve().parent / publie
        cible.parent.mkdir(parents=True, exist_ok=True)
        if not cible.is_file() or cible.read_bytes() != octets:
            cible.write_bytes(octets)
        dest[publie] = str(cible)
    modes = " + ".join(m for m in [th["prefere"]] + [m for m in pal if m != th["prefere"]])
    suit = ", follows the device" if len(pal) > 1 else ""
    repris = f"; {' and '.join(th['repris'])} taken from base {th['base']}" if th["repris"] else ""
    print(f"theme {th['nom']} ({pourquoi}): {modes}{suit}{repris}")
    for n in notes:
        print(n)
    nm = len(data.get("messages") or [])
    nv = len(visuels_du_quiz(data))
    print(f"{out}: {len(data['questions'])} questions, {nm} messages, {nv} visuals, round {data['tour']}"
          + ("" if langue == LANGUE_DEF else f", interface {langue}"))
    if pourquoi == "default" and not ASTUCE_THEME.exists():
        print(textes["build"]["astuce_theme"])
        try:
            ASTUCE_THEME.parent.mkdir(parents=True, exist_ok=True)
            ASTUCE_THEME.touch()
        except OSError:
            pass
    equipe = data.get("equipe") is True
    if not equipe and any(isinstance(o, dict) and "implique" in o
                          for q in data["questions"] for o in (q.get("options") or [])):
        print("note: \"implique\" only shows in a quiz with others (equipe), it does nothing in this solo quiz")
    if dest:
        total = sum(len(o) for o in fichiers.values())
        print(f"images: {len(dest)} file(s), {total / 1048576:.1f} MB")
        for ou, im in visuels_du_quiz(data):
            if "src" in im and len(fichiers[im["src"]]) > IMAGE_LOURDE:
                print(f"  {ou}: heavy image ({len(fichiers[im['src']]) / 1048576:.1f} MB), the page will load slowly: shrink it if you can")
        print("to publish in files: " + json.dumps(dest, ensure_ascii=False))
    print(f"{'with others' if equipe else 'solo'}, capabilities to pass as is: "
          + json.dumps(capacites(equipe, bool(dest)), ensure_ascii=False))
    if nv:
        print(f"visuals to check: python3 {ICI / 'check_visuals.py'} {out}")


if __name__ == "__main__":
    main()
