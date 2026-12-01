import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

import app.main as api
from app.models import Analysis
from app.schemas import AnalyzeAccepted, AnalyzeRequest


def test_save_request_defaults_false_and_accepts_true() -> None:
    base = {"symbol": "BTC/USDT", "timeframe": "1h", "deposit": 1000}
    assert AnalyzeRequest(**base).save is False
    assert AnalyzeRequest(**base, save=True).save is True
    assert AnalyzeRequest(**base).strategy == "fibdiv"
    assert AnalyzeRequest(**base, strategy="fib_reaction").strategy == "fib_reaction"
    with pytest.raises(ValueError):
        AnalyzeRequest(**base, strategy="unknown")
    with pytest.raises(ValueError):
        AnalyzeRequest(**base, strategy="fib_reaction", save=True)


def test_analyze_request_requires_positive_deposit() -> None:
    base = {"symbol": "BTC/USDT", "timeframe": "1h"}
    with pytest.raises(ValueError):
        AnalyzeRequest(**base)
    with pytest.raises(ValueError):
        AnalyzeRequest(**base, deposit=0)


def test_analysis_model_persists_save_with_false_default() -> None:
    assert Analysis.save.default.arg is False
    assert Analysis.__table__.columns["save"].nullable is False
    assert Analysis.strategy.default.arg == "fibdiv"


def test_save_migration_adds_non_nullable_false_default() -> None:
    migration = Path("migrations/versions/0002_analysis_save.py").read_text()
    assert 'revision = "0002_analysis_save"' in migration
    assert 'down_revision = "0001_stage1_mvp"' in migration
    assert 'sa.Column("save", sa.Boolean(), nullable=False, server_default=sa.false())' in migration


def test_api_persists_save_option(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeSession:
        record: Analysis | None = None

        def add(self, record: Analysis) -> None:
            self.record = record

        def commit(self) -> None:
            pass

        def refresh(self, record: Analysis) -> None:
            record.id = UUID("00000000-0000-0000-0000-000000000001")

    class FakePool:
        async def enqueue_job(self, *_args: object) -> None:
            pass

    session = FakeSession()
    monkeypatch.setattr(api.app, "state", SimpleNamespace(arq_pool=FakePool()))
    response = asyncio.run(
        api.analyze(
            AnalyzeRequest(symbol="BTC/USDT", timeframe="1h", deposit=1000, save=True),
            cast(Session, session),
        )
    )
    assert isinstance(response, AnalyzeAccepted)
    assert session.record is not None and session.record.save is True


def test_api_persists_selected_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeSession:
        record: Analysis | None = None

        def add(self, record: Analysis) -> None:
            self.record = record

        def commit(self) -> None:
            pass

        def refresh(self, record: Analysis) -> None:
            record.id = UUID("00000000-0000-0000-0000-000000000002")

    class FakePool:
        async def enqueue_job(self, *_args: object) -> None:
            pass

    session = FakeSession()
    monkeypatch.setattr(api.app, "state", SimpleNamespace(arq_pool=FakePool()))
    asyncio.run(
        api.analyze(
            AnalyzeRequest(
                symbol="BTC/USDT", timeframe="1h", deposit=1000, strategy="fib_reaction"
            ),
            cast(Session, session),
        )
    )
    assert session.record is not None and session.record.strategy == "fib_reaction"


def test_strategy_migration_is_created_but_not_applied() -> None:
    migration = Path("migrations/versions/0003_analysis_strategy.py").read_text()
    assert 'revision = "0003_analysis_strategy"' in migration
    assert 'down_revision = "0002_analysis_save"' in migration
    assert 'server_default="fibdiv"' in migration
