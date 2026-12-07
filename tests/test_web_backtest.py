from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"


def test_history_view_reads_the_backtest_endpoint() -> None:
    index = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "app.js").read_text(encoding="utf-8")
    nginx = (WEB / "nginx.conf").read_text(encoding="utf-8")

    assert 'id="history-view"' in index
    assert 'id="history-form"' in index
    assert 'data-view-target="history"' in index
    assert "/backtest/${symbol}" in script
    assert "location ^~ /backtest/" in nginx
