"""Offline inventory of public Tushare documentation. No token or SDK is needed."""
from functools import lru_cache
from importlib.resources import files
import gzip
import json


@lru_cache(maxsize=1)
def catalog():
    """Return the packaged, read-only snapshot. An entry is documentation, not account access."""
    raw = files("lqw").joinpath("tushare_catalog_data.json.gz").read_bytes()
    return json.loads(gzip.decompress(raw))


@lru_cache(maxsize=1)
def _entries_by_id():
    return {row["id"]: row for row in catalog()["entries"]}


def entry_for(doc_id):
    """Resolve the stable document/variant ID, or return None when it does not exist."""
    return _entries_by_id().get(str(doc_id))


def search_entries(query="", product=None, category=None):
    """Search documented names and fields. Multiple space-delimited terms must all match."""
    terms = query.casefold().split()
    matches = []
    for row in catalog()["entries"]:
        if product and row["product"] != product or category and row["category"] != category:
            continue
        parts = [row["api"] or "", *row["path"], row["title"], row["description"]]
        for field in row["inputs"] + row["outputs"]:
            parts.extend([field["name"], field["description"]])
        index = " ".join(parts).casefold()
        if all(term in index for term in terms):
            matches.append(row)
    return matches
