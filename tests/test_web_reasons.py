import re
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[1] / "web" / "app.js"

REASON_CODES = (
    "ray_unavailable",
    "confirmed_bias_unavailable",
    "impulse_unavailable",
    "break_confirmation_required",
    "no_entry",
)


def test_no_trade_reasons_have_russian_explanations() -> None:
    source = APP_JS.read_text(encoding="utf-8")
    for code in REASON_CODES:
        match = re.search(
            rf'^\s{{2}}{re.escape(code)}:\s*\{{\s*title:\s*"([^"]+)",\s*copy:\s*"([^"]+)"',
            source,
            re.MULTILINE,
        )
        assert match is not None, code
        title, copy = match.groups()
        assert re.search(r"[А-Яа-яЁё]", title), code
        assert re.search(r"[А-Яа-яЁё]", copy), code
