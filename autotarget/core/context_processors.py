from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "static" / "css" / "app.css"


def asset_version(request) -> dict:
    """`?v=` on the stylesheet link: a browser keeps the old file otherwise (dev server; in Docker the hashed name
    from CompressedStaticFilesStorage does the same)."""
    try:
        return {"asset_version": int(CSS.stat().st_mtime)}
    except OSError:
        return {"asset_version": 0}
