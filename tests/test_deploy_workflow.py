from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_deploy_recreates_web_after_api_so_nginx_resolves_its_new_ip() -> None:
    workflow = (ROOT / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8")

    assert "docker compose up -d --force-recreate --no-deps web" in workflow
    assert 'web_state' in workflow
    assert '"$web_state" == "healthy"' in workflow
