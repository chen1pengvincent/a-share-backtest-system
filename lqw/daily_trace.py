"""Read saved daily decisions without reconstructing historical candidates."""
import json


def day_rows(path, day):
    if not path.is_file():
        return []
    with path.open() as stream:
        return [row for line in stream if (row := json.loads(line)).get('date') == day]


def trace(output, day):
    decisions = day_rows(output / 'decisions-run.jsonl', day)
    decision = decisions[0] if decisions else None
    execute_date = decision['plan']['execute_date'] if decision else None
    return {'date': day, 'decision': decision,
            'closing_account': day_rows(output / 'daily-run.jsonl', day),
            'opening_fills': day_rows(output / 'trades-run.jsonl', day),
            'opening_volume_caps': day_rows(output / 'caps-run.jsonl', day),
            'planned_volume_caps': day_rows(output / 'caps-run.jsonl', execute_date) if execute_date else [],
            'planned_execution_date': execute_date,
            'planned_execution': day_rows(output / 'execution-outcomes-run.jsonl', execute_date) if execute_date else []}
