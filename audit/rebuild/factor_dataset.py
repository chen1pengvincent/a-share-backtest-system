"""Read the compact panel through the existing factor research contract."""
import json
from pathlib import Path
import numpy as np
from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset
from lqw.v04_strategy import test_strategy
from strategy_adapter import StrategyAdapter


class CompactFactorDataset(Dataset):
    def __init__(self, panel, codes=None):
        spec = test_strategy('momentum')
        if codes is not None:
            spec['universe']['include_codes'] = codes
        self.adapter = StrategyAdapter(panel, spec)
        self.panel = panel
        self.calendar = panel.calendar
        self.date_index = {day: i for i, day in enumerate(panel.calendar)}
        selected = set(self.adapter.entry_ids)
        self.securities = {row['security_id']: row for row in panel.securities
                           if row['security_id'] in selected}
        self.identity = panel.meta['dataset_identity']
        self.evidence = 'synthetic' if panel.meta.get('evidence_kind') == 'synthetic' else 'latest_series'
        self.data = dict(panel.meta, evidence_kind=self.evidence)
        if codes is None and panel.root:
            from lqw.v04_scope import bind_archived_membership
            root = Path(panel.root)
            manifest_path = root / 'manifest.json'
            manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
            owner = self.data.get('source_evidence_id')
            registered = {name: {'owner_id': owner, 'sha256': identity,
                                  'size': (root / name).stat().st_size}
                          for name, identity in manifest.get('files_sha256', {}).items()
                          if (root / name).is_file()}
            bind_archived_membership(self, root, registered)

    def at(self, sid, day, *, formal=False):
        if formal:
            raise ResearchBlocked('factor_point_in_time', '此数据版本用于最新历史序列探索。')
        indices = self.adapter.rows[sid]
        dates = self.panel.arrays['date'][indices]
        ordinal = self.date_index.get(day)
        if ordinal is None:
            return None
        pos = np.searchsorted(dates, ordinal)
        return self.adapter._bar(int(indices[pos])) if pos < len(indices) and dates[pos] == ordinal else None

    def context(self, day, *, history_window=80, readonly_history=False, **kwargs):
        self.adapter.window = history_window
        return self.adapter.context(self.date_index[day], {'cash': '0', 'lots': [], 'pending_sells': {}})
