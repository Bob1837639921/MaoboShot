"""Shared Qt palettes and layout metrics. Old preferences are read, never offered."""
THEME_LABELS = {
    "fluent": "Fluent · 云雾",
    "apple": "Apple · 极简",
    "raycast": "Raycast · 夜幕",
    "peach": "奶杏 · 蜜桃",
}
THEME_ORDER = tuple(THEME_LABELS)
_LEGACY = {"light": "apple", "dark": "raycast", "graphite": "raycast",
           "signal": "raycast", "blueprint": "fluent"}


def normalize_theme(name):
    if not isinstance(name, str):
        return "fluent"
    return name if name in THEME_LABELS else _LEGACY.get(name, "fluent")


def _palette(*, bg, surface, subtle, border, text, muted, primary, hover, pressed,
             ai, google, sidebar, active, radius, control, padding, width, size, gap, danger="#B52445"):
    return dict(
        window_bg=bg, surface=surface, surface_subtle=subtle, border=border,
        text=text, muted=muted, primary=primary, primary_hover=hover,
        primary_pressed=pressed, ai_accent=ai, google_accent=google,
        danger=danger,
        settings_bg=bg, settings_sidebar=sidebar, settings_card=surface,
        settings_input=subtle, settings_input_border=border, settings_hover=active,
        settings_button=subtle, settings_button_hover=active, settings_button_text=text,
        sidebar_text=text, divider=border, active=active, radius=radius,
        control=control, padding=padding, width=width, size=size, gap=gap,
    )


THEME_PALETTES = {
    "fluent": _palette(
        bg="#EDF4FC", surface="#FFFFFF", subtle="#F7FAFF", border="#CFDDEB",
        text="#16283E", muted="#50647B", primary="#0067B8", hover="#005CA5",
        pressed="#004D8D", ai="#115DB0", google="#126D67", sidebar="#E2EDFA",
        active="#D2E6FC", radius=15, control=8, padding=18, width=548, size=16, gap=10),
    "apple": _palette(
        bg="#FFFFFF", surface="#FFFFFF", subtle="#F4F5F7", border="#E0E2E6",
        text="#1D1D20", muted="#60626A", primary="#0062CB", hover="#0057B6",
        pressed="#004A9C", ai="#005FC4", google="#53565E", sidebar="#F4F5F7",
        active="#E4EBF6", radius=21, control=12, padding=23, width=564, size=17, gap=13),
    "raycast": _palette(
        bg="#1C1C20", surface="#25252B", subtle="#2D2D35", border="#404049",
        text="#F5F5F7", muted="#B4B4C2", primary="#BA364C", hover="#CE425B",
        pressed="#9D293F", ai="#FF91A3", google="#C7BEFF", sidebar="#17171B",
        active="#39343F", radius=13, control=7, padding=15, width=530, size=15, gap=7, danger="#FF969B"),
    "peach": _palette(
        bg="#FFF4E9", surface="#FFFCF8", subtle="#FFF9F3", border="#E8CDBF",
        text="#482F35", muted="#795861", primary="#B43C60", hover="#A42F51",
        pressed="#892440", ai="#AC345A", google="#895016", sidebar="#FCE6DA",
        active="#FADCD8", radius=27, control=17, padding=19, width=544, size=16, gap=11),
}


def theme_palette(theme_name):
    return THEME_PALETTES[normalize_theme(theme_name)]


def effective_theme(config):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    theme = normalize_theme(config.get("THEME"))
    if config.get("FOLLOW_SYSTEM"):
        if QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            return "raycast"
        if theme == "raycast":
            return "fluent"
    return theme
