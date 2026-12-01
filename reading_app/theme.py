"""Design tokens and shared styles for the app.

Mood: warm paper background, deep teal accent, softly rounded cards.
Change the colors here (PALETTE_*) and the whole app follows, in light and dark mode.
"""

from __future__ import annotations

import colorsys

import flet as ft

# Shape ---------------------------------------------------------------------

R_CARD = 16
R_FIELD = 12
R_DIALOG = 24
R_COVER = 14
GAP = 12

# Colors: light ("paper") and dark ("night reading lamp") -------------------------

PALETTE_LIGHT = dict(
    primary="#1F6F6B",
    on_primary="#FFFFFF",
    primary_container="#D6ECE9",
    on_primary_container="#0B3B38",
    secondary="#B5651D",
    secondary_container="#F6E3CF",
    on_secondary_container="#4A2A08",
    surface="#FBF8F3",
    on_surface="#2A2622",
    on_surface_variant="#6B645C",
    outline="#CFC7BB",
    outline_variant="#E6DFD3",
    surface_container_low="#F5F1EA",
    surface_container="#F0EBE2",
    surface_container_high="#EAE4D9",
    surface_container_highest="#E4DDD0",
    error="#B3261E",
)

PALETTE_DARK = dict(
    primary="#7CC9C3",
    on_primary="#06302D",
    primary_container="#164B47",
    on_primary_container="#CBEFEB",
    secondary="#E4A56B",
    secondary_container="#4A2F14",
    on_secondary_container="#F6E3CF",
    surface="#16130F",
    on_surface="#EDE7DD",
    on_surface_variant="#B5ADA2",
    outline="#5A534A",
    outline_variant="#332E28",
    surface_container_low="#1D1914",
    surface_container="#221E19",
    surface_container_high="#2A251F",
    surface_container_highest="#332D26",
    error="#F2B8B5",
)


def make_theme(dark: bool) -> ft.Theme:
    palette = PALETTE_DARK if dark else PALETTE_LIGHT
    rounded = lambda r: ft.RoundedRectangleBorder(radius=r)  # noqa: E731
    return ft.Theme(
        use_material3=True,
        color_scheme=ft.ColorScheme(**palette),
        scaffold_bgcolor=palette["surface"],
        appbar_theme=ft.AppBarTheme(
            bgcolor=palette["surface"],
            elevation=0,
            center_title=False,
            toolbar_height=60,
            title_text_style=ft.TextStyle(size=20, weight=ft.FontWeight.W_700, color=palette["on_surface"]),
        ),
        navigation_bar_theme=ft.NavigationBarTheme(
            bgcolor=palette["surface_container_low"],
            indicator_color=palette["primary_container"],
            elevation=0,
            height=68,
        ),
        dialog_theme=ft.DialogTheme(
            bgcolor=palette["surface"],
            elevation=0,
            shape=rounded(R_DIALOG),
            title_text_style=ft.TextStyle(size=19, weight=ft.FontWeight.W_700, color=palette["on_surface"]),
        ),
        text_theme=ft.TextTheme(
            # Set the color explicitly: a text style without one falls back to black, unreadable in dark mode.
            body_medium=ft.TextStyle(size=15, height=1.45, color=palette["on_surface"]),
            body_large=ft.TextStyle(size=16, height=1.5, color=palette["on_surface"]),
            body_small=ft.TextStyle(size=13, height=1.4, color=palette["on_surface_variant"]),
            label_large=ft.TextStyle(color=palette["on_surface"]),
            title_medium=ft.TextStyle(color=palette["on_surface"]),
            title_large=ft.TextStyle(color=palette["on_surface"]),
            headline_small=ft.TextStyle(color=palette["on_surface"]),
        ),
    )


# Small helpers ------------------------------------------------------------------


def shade(hex_color: str, factor: float) -> str:
    """Lighten (factor > 1) or darken (factor < 1) a #RRGGBB color."""
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    r, g, b = colorsys.hls_to_rgb(h, max(0.0, min(1.0, l * factor)), s)
    return "#{:02X}{:02X}{:02X}".format(round(r * 255), round(g * 255), round(b * 255))


def cover_gradient(hex_color: str) -> ft.LinearGradient:
    """A soft diagonal gradient, so generated covers look like real book covers."""
    return ft.LinearGradient(
        begin=ft.Alignment(-1, -1),
        end=ft.Alignment(1, 1),
        colors=[shade(hex_color, 1.18), shade(hex_color, 0.82)],
    )


def soft_shadow() -> list[ft.BoxShadow]:
    return [ft.BoxShadow(blur_radius=14, spread_radius=0, offset=ft.Offset(0, 4), color=ft.Colors.with_opacity(0.16, "#000000"))]


def card_style() -> dict:
    """Keyword arguments that make a Container look like a card."""
    return dict(
        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
        border_radius=R_CARD,
    )


def section_title(text: str) -> ft.Text:
    return ft.Text(text, size=13, weight=ft.FontWeight.W_700, color=ft.Colors.ON_SURFACE_VARIANT)


def empty_state(icon: str, title: str, subtitle: str = "", expand: bool = True) -> ft.Control:
    """A calm, centered placeholder for empty lists. Use expand=False inside scrolling columns."""
    lines: list[ft.Control] = [
        ft.Container(
            width=84,
            height=84,
            border_radius=42,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            alignment=ft.Alignment(0, 0),
            content=ft.Icon(icon, size=38, color=ft.Colors.ON_PRIMARY_CONTAINER),
        ),
        ft.Text(title, size=17, weight=ft.FontWeight.W_700, text_align=ft.TextAlign.CENTER),
    ]
    if subtitle:
        lines.append(ft.Text(subtitle, color=ft.Colors.ON_SURFACE_VARIANT, text_align=ft.TextAlign.CENTER))
    return ft.Container(
        expand=expand,
        alignment=ft.Alignment(0, 0),
        padding=ft.Padding(24, 24 if expand else 36, 24, 24 if expand else 36),
        content=ft.Column(lines, spacing=14, horizontal_alignment=ft.CrossAxisAlignment.CENTER, tight=True),
    )


def style_inputs(control: ft.Control) -> None:
    """Give every text field and dropdown under `control` the same rounded, filled look."""
    if isinstance(control, (ft.TextField, ft.Dropdown)):
        # One border per control state (the older border_radius / border_color properties are deprecated).
        control.border = {
            ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                border_radius=R_FIELD, side=ft.BorderSide(1, ft.Colors.OUTLINE_VARIANT)
            ),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                border_radius=R_FIELD, side=ft.BorderSide(2, ft.Colors.PRIMARY)
            ),
        }
        control.filled = True
        control.bgcolor = ft.Colors.SURFACE_CONTAINER
    for attr in ("content", "controls", "leading", "title"):
        child = getattr(control, attr, None)
        if child is None:
            continue
        for item in child if isinstance(child, list) else [child]:
            if isinstance(item, ft.Control):
                style_inputs(item)


def pill_button_style() -> ft.ButtonStyle:
    return ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=14), padding=ft.Padding(20, 14, 20, 14))
