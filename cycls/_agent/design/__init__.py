"""Design generation — a thin client to the shared cycls-design service. See docs/notes/design.md."""
from .client import (Rendered, Unavailable, add_fonts, apply, configured, evaluate, export, export_back, export_page, export_slide,
                     font_key, give_font, import_deck, import_figma, inspect, outline, render, slides)

__all__ = ["Rendered", "Unavailable", "add_fonts", "apply", "configured", "evaluate", "export", "export_back", "export_page", "export_slide",
           "font_key", "give_font", "import_deck", "import_figma", "inspect", "outline", "render", "slides"]
