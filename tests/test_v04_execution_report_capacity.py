"""Report aggregation must not retain past full account snapshots."""
from lqw import v04_service as service, v04_reports as reports
from lqw.store import Store


def test_report_and_resume_match_full_saved_execution_without_retaining_accounts(tmp_path, monkeypatch):
    store = Store(tmp_path)
    data = service.Dataset(service.demo_dataset())
    strategy = service.save_strategy(store, service.templates()["momentum"])["definition"]
    study = service.templates()["study_template"]
    study.update(start_date=data.calendar[21], end_date=data.calendar[25])
    original = reports.execution_delay_report
    observed = []

    def verify(plans, fills, calendar, *, execution_results=(), **kwargs):
        plans, rows = list(plans), list(execution_results)
        assert rows and all("account" not in row and "fills" not in row for row in rows)
        full = [step["execution"] for step in store.iter_documents("v04_backtest_step") if step.get("execution")]
        assert full and all("account" in row for row in full)
        actual = original(plans, fills, calendar, execution_results=rows, **kwargs)
        expected = original(plans, fills, calendar, execution_results=full, **kwargs)
        assert actual == expected
        observed.append(len(rows))
        return actual

    monkeypatch.setattr(reports, "execution_delay_report", verify)
    first = service.backtest(store, data, strategy, study, account_id="capacity", initial_cash="10000")
    second = service.backtest(store, data, strategy, study, account_id="capacity", initial_cash="10000")
    assert first["metrics"] == second["metrics"] and first["fills"] == second["fills"]
    assert observed == [4, 4]
