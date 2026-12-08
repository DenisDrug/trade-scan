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


def test_backtest_run_form_polls_job_status_without_blocking_the_page() -> None:
    index = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "app.js").read_text(encoding="utf-8")
    styles = (WEB / "styles.css").read_text(encoding="utf-8")

    assert 'id="backtest-form"' in index
    assert 'id="backtest-job"' in index
    assert 'id="backtest-job-timer"' in index
    assert "fetch(`${API_BASE}/backtest/jobs`" in script
    assert "/backtest/jobs/current" in script
    assert "setInterval(updateBacktestTimer, 1000)" in script
    assert ".backtest-job {" in styles
    assert "overlay" not in script.lower()
