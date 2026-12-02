import re

_CC_RE = re.compile(
    r"creativecommons\.org/(?:licenses|licences)/(?P<code>[a-z\-]+)/(?P<version>[\d.]+)", re.I
)
_PD_RE = re.compile(
    r"creativecommons\.org/publicdomain/(?P<kind>zero|mark)/(?P<version>[\d.]+)", re.I
)


def normalise_licence(url="", text=""):
    """Return (short_name, is_open).

    Any Creative Commons licence (including NC and ND variants), CC0 and the Public Domain Mark
    count as open. MERMAID is non-commercial and only resizes images, which CC treats as a format
    change rather than an adaptation. Anything else (plain "Copyright", "All rights reserved",
    no licence at all) is not open.
    """
    for candidate in (url or "", text or ""):
        m = _CC_RE.search(candidate)
        if m:
            return f"CC {m.group('code').upper()} {m.group('version')}", True
        m = _PD_RE.search(candidate)
        if m:
            name = "CC0" if m.group("kind").lower() == "zero" else "Public Domain Mark"
            return f"{name} {m.group('version')}", True

    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return "unknown", False
    if re.search(r"copyright|all rights reserved|©", text, re.I):
        return "Copyright", False
    return text[:100], False


def is_open_licence_name(short_name):
    """True for a short name produced by normalise_licence() for an open licence."""
    return bool(short_name) and short_name.startswith(("CC ", "CC0 ", "Public Domain Mark "))
