"""Approved application accent choices; independent of Git object colors."""

DEFAULT_ACCENT = "purple"

# Stable persisted IDs, Russian names, accessible light/dark foreground shades.
ACCENTS = {
    "purple": ("Фиолетовый", "#5744c8", "#a697ff"),
    "blue": ("Синий", "#2456a3", "#7eb5ff"),
    "teal": ("Бирюзовый", "#0a6063", "#64d5d4"),
    "green": ("Зелёный", "#286134", "#89d599"),
    "pink": ("Розовый", "#963672", "#f2a0d4"),
    "orange": ("Оранжевый", "#8e410b", "#ffbd80"),
}


def normalize_accent(value):
    return value if isinstance(value, str) and value in ACCENTS else DEFAULT_ACCENT


def accent_color(value, theme):
    return ACCENTS[normalize_accent(value)][2 if theme == "dark" else 1]


def mix_color(base, color, amount):
    """Mix two RGB colors once, when a palette is selected."""
    rgb = tuple(round(int(base[i:i+2],16)*(1-amount) + int(color[i:i+2],16)*amount)
                for i in (1,3,5))
    return "#{:02x}{:02x}{:02x}".format(*rgb)
