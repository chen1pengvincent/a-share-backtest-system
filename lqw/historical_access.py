"""The Phase 1 workspace only collects through the registered update pipeline."""
from .contracts import ResearchBlocked

MESSAGE='本期工作区的联网采集须使用已登记、限额和保留原件的历史更新流程。旧连接探测、样本采集、定时联网及凭据验证在此停用；本地导入和资料核验继续可用。'


def require_legacy_network_allowed(store):
    if store.meta('historical_data_mode',False):
        raise ResearchBlocked('historical_network_requires_update',MESSAGE)


def guard_task(store,kind,payload):
    if (kind in {'probe','data_sample','daily'}
        or kind=='data_collect' and payload.get('offline_seal') is not True):
        require_legacy_network_allowed(store)
