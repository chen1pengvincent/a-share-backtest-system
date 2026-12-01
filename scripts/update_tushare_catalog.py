"""Regenerate public documentation metadata. Build-only requirements: beautifulsoup4 and curl.

python3 scripts/update_tushare_catalog.py --cache /tmp/tushare-docs --refresh
Use --as-of YYYY-MM-DD to reproduce a capture from the same cached pages.
This command never calls the financial data API and takes no credentials.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urljoin

from bs4 import BeautifulSoup


ORIGIN = "https://tushare.pro"
INDEX = ORIGIN + "/document/2"
POINTS = ORIGIN + "/document/1?doc_id=108"
FREQUENCY = ORIGIN + "/document/1?doc_id=290"
API_NAME = r"[A-Za-z][A-Za-z_0-9]*"
DATE_INPUT = re.compile(r"(?:date|quarter|month|period|year|^start_|^end_|time$|^m$|^q$)")
SINGLE_PERMISSION = re.compile(r"单独.{0,12}(?:开通|权限|数据服务)|独立权限|另行开通|单开|开通.{0,10}勾选|勾选.{0,16}[”」]|权限中心申请|不在积分权限")
EXTRA_POINTS = re.compile(r"(\d+)\s*(?:个?积分|分可调取|分以上)")
LIMIT = re.compile(r"(?:单次|每次|一次|最多|最大|限量)[^，。,：:\n\d]{0,14}(\d+)\s*(?:条|行|笔|[,，。；;\n]|$)")
RPM = re.compile(r"每分钟[^，。；\n\d]{0,13}(\d+)\s*(?:频次|次)|(?<!\d)(\d+)\s*次\s*/\s*(?:分钟|min)", re.I)


def compact(s):
    return re.sub(r"\s+", " ", s).strip()


def html(raw):
    return BeautifulSoup(raw, "html.parser", from_encoding="utf-8")


def fetch(path, url, refresh):
    if refresh or not path.is_file():
        target = path.with_suffix(".part")
        subprocess.run(["curl", "--fail", "--silent", "--show-error", "--retry", "2",
                        "--connect-timeout", "8", "--max-time", "35", "--output", str(target), url],
                       check=True)
        if b'class="content"' not in target.read_bytes():
            raise ValueError(f"Official content missing at {url}")
        target.replace(path)
    return path.read_bytes()


def navigation(raw):
    result = []
    def walk(group, parents):
        for node in group.find_all("li", recursive=False):
            link = node.find("a", recursive=False)
            path = [*parents, compact(link.get_text())]
            sub = node.find("ul", recursive=False)
            href = link.get("href", "")
            match = re.fullmatch(r"/document/2\?doc_id=(\d+)", href)
            if not match:
                raise ValueError(f"Unknown document link: {href}")
            result.append({"id": match[1], "url": urljoin(ORIGIN, href), "path": path, "leaf": not sub})
            if sub:
                walk(sub, path)
    walk(html(raw).select_one("#jstree > ul"), [])
    return result


def point_table(raw):
    rows = {}
    for tr in html(raw).select(".content table tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.select("td")]
        if len(cells) == 4 and re.fullmatch(API_NAME, cells[1]):
            match = re.match(r"(\d+)", cells[3])
            if match:
                rows[cells[1]] = int(match[1])
    return rows


def boolean(s):
    return {"Y": True, "N": False, "是": True, "否": False}.get(s.strip().upper())


def parameters(content):
    primary, outputs, alternate = [], [], {}
    for table in content.select("table"):
        trs = table.find_all("tr")
        if not trs:
            continue
        headers = [compact(c.get_text()) for c in trs[0].find_all(["th", "td"])]
        if not (("名称" in headers and "类型" in headers and "描述" in headers)
                or headers[:3] == ["字段", "类型", "中文含义"]):
            continue
        label = next((compact(p.get_text()) for p in table.find_all_previous(["p", "h3", "h4", "h5", "strong"], limit=4)
                      if compact(p.get_text())), "")
        is_output = ("输出" in label or "输出" in "".join(headers) or "默认显示" in headers
                     or headers[:3] in (["名称", "类型", "描述"], ["字段", "类型", "中文含义"]))
        variant = re.search(rf"({API_NAME})输入参数", label)
        bucket = outputs if is_output else primary
        if variant:
            bucket = alternate.setdefault(variant[1], [])
        for tr in trs[1:]:
            cells = [compact(c.get_text(" ", strip=True)) for c in tr.find_all(["td", "th"])]
            row = dict(zip(headers, cells))
            name = row.get("名称") or row.get("字段", "")
            if not name:
                continue
            description = row.get("描述", row.get("中文含义", ""))
            # Keep factual field names, units, restrictions and enumerations. Do not carry example tables.
            field = {"name": name, "type": row.get("类型", ""), "description": description}
            if is_output:
                field["default"] = boolean(row.get("默认显示", row.get("默认输出", "")))
                if "必选" in row:
                    field["document_required"] = boolean(row["必选"])
            else:
                field["required"] = boolean(row.get("必选", row.get("必须", "")))
            bucket.append(field)
    return primary, outputs, alternate


def points_in(text):
    match = EXTRA_POINTS.search(text)
    if match:
        return int(match[1])

    after_label = re.search(r"积分(?:达到|需满|须满)\s*(\d+)", text)
    if after_label:
        return int(after_label[1])
    if re.search(r"积分[：:]?\s*免费|免费开放", text):
        return 0
    return None


def short_lines(rows, length):
    return "；".join(dict.fromkeys(rows))[:length]


def documents(node, raw, points):
    c = html(raw).select_one(".content")
    if not c or not c.find(["h1", "h2", "h3"]):
        raise ValueError(f"Invalid document {node['id']}")
    for br in c.select("br"):
        br.replace_with("\n")
    paragraphs = [compact(line) for p in c.find_all("p", recursive=False)
                  for line in p.get_text().splitlines() if compact(line)]
    intro = []
    for line in paragraphs:
        if re.fullmatch(r"(?:[a-z_]+)?(?:输入参数|接口参数|接口用法|输出参数)", line):
            break
        intro.append(line)
    name_match = re.search(rf"(?:接口名称|接口名|接口|API)\s*[:：]\s*({API_NAME})", "\n".join(intro), re.I)
    api = name_match[1] if name_match else None
    title = node["path"][-1]
    primary, outputs, alternate = parameters(c)
    general = [p for p in intro if "_vip" not in p]
    permission = [p for p in general if re.match(r"(?:数据)?(?:权限|积分|调取说明|本接口数据需)", p)]
    if not permission:
        permission = [p for p in general if "积分" in p or SINGLE_PERMISSION.search(p)]
    # Derive tier and request restrictions from their own clauses; a dependency's
    # threshold (e.g. futures contract mapping) does not grant the parent data.
    access = short_lines(permission, 300)
    separate = bool(SINGLE_PERMISSION.search(access))
    minimum = points_in(access)
    if minimum is None and not separate and api in points:
        minimum = points[api]
        access = f"{access}；平台权限表列出 {minimum} 积分".strip("；")
    special = True if separate else False if minimum is not None else None
    text = "\n".join(general)
    constraints = [p for p in general if re.search(r"限量|每分钟|每次|单次|至少.{0,5}(?:输入|选择|填写)|只能按|二选一|二选其一", p)]
    constraints.extend(p for p in paragraphs[len(intro):] if len(p)<175 and re.match(r"注[：:]|提示[：:]",p)
                       and re.search(r"至少|一次|二选|必须|只能|仅支持|限量|必填",p))
    cap = LIMIT.search(text + "\n" + "\n".join(constraints))
    frequency = RPM.search(text)
    if frequency:
        frequency = int(frequency[1] or frequency[2])
    mode = "dated" if any(DATE_INPUT.search(f["name"]) for f in primary) else "snapshot"
    if api and (api.startswith("rt_") or "实时" in title):
        mode = "realtime"
    if api in {"p_save", "p_delete"}:
        mode = "write"
    transport = "sdk" if api == "pro_bar" else "http" if api else "unconfirmed"
    if not api:
        mode = "manual"
    stopped = bool(re.search(r"[（(]停(?:止更新)?[）)]|已(?:经)?停止更新", title + "\n" + text))
    if "旧" in title and "新数据请通过" in text:
        stopped = True
    description = next((re.sub(r"^(?:接口)?描述\s*[:：]\s*", "", p) for p in general
                        if re.match(r"(?:接口)?描述\s*[:：]", p)), title)
    description = re.split(r"[。；\n]", description)[0][:110]
    if api == "daily" and "本接口是未复权行情" in text:
        description = "A 股未复权日线，停牌期间无行情。"
    if api is None:
        if "网盘" in text:
            access = "需单独联系提供方并按交付约定获取 CSV。"
        description = "期货 Tick 资料通过 CSV 网盘交付。" if "网盘" in text else title
    if api in alternate:
        primary = alternate.pop(api)
    row = {"id": node["id"], "doc_id": node["id"], "title": title, "api": api,
           "product": node["path"][0], "category": node["path"][-2], "path": node["path"],
           "url": node["url"], "description": description, "inputs": primary, "outputs": outputs,
           "access": access, "limits": short_lines(constraints, 400), "minimum_points": minimum,
           "separate_permission": special, "rpm": frequency, "page_size": int(cap[1]) if cap else None,
           "discontinued": stopped, "transport": transport, "query_mode": mode, "variants": []}
    row["max_rows"] = row["page_size"]
    row["field_note"] = ""
    if not outputs and api == "pro_bar":
        row["field_note"] = "SDK 在本地计算，输出随资产、频率、复权及指标选项变化。"
        if "具体输出的数据指标" in "\n".join(paragraphs):
            row["output_references"] = [m[1] for p in paragraphs
                                        if (m := re.search(r"Daily[：:]\s*(https://tushare\.pro/document/2\?doc_id=\d+)", p))]
    formal = re.search(r"(?:正式权限(?:需[要]?|.{0,3}需要)?\s*(\d+)\s*积分|(\d+)\s*积分有正式权限)", access)
    row["formal_points"] = int(formal[1] or formal[2]) if formal else None
    if formal and row["formal_points"] != minimum:
        formal_rate = RPM.search(access[formal.end():])
        if formal_rate:
            row["formal_rpm"] = int(formal_rate[1] or formal_rate[2])
            if not RPM.search(access[:formal.start()]):
                row["rpm"] = None
    variants = []
    for line in intro:
        if not api:
            break
        vip = api + "_vip"
        if re.search(rf"\b{vip}\b", line, flags=re.ASCII) and vip not in row["variants"]:
            inputs = [dict(f) for f in primary]
            for f in inputs:
                if f["name"] == "period":
                    f["required"] = True
                elif f["name"] == "ts_code":
                    f["required"] = False
            variants.append(dict(row, id=f"{node['id']}:{vip}", api=vip, title=f"{title}（季度批量）",
                                 variant_of=node["id"], minimum_points=points_in(line), formal_points=None,
                                 access=f"按报告期取全市场，文档标示 {points_in(line)} 积分。",
                                 limits="按报告期查询全市场。单次上限请以该批量接口实际返回为准。",
                                 inputs=inputs, page_size=None, max_rows=None, rpm=None, query_mode="dated", variants=[]))
            row["variants"].append(vip)
    # Some realtime replay methods are documented within another page and have a
    # separate input table. A later merge prefers a dedicated page when one exists.
    found = set(alternate)
    for p in intro:
        found.update(re.findall(r"(?:接口名[：:]\s*)(rt_[a-z_]+_daily)", p))
    for name in sorted(found):
        inputs = [dict(f) for f in alternate.get(name, primary)]
        if name.endswith("_daily"):
            for f in inputs:
                if f["name"] == "ts_code":
                    f["required"] = True
                    f["description"] = "单个标的代码"
            variants.append(dict(row, id=f"{node['id']}:{name}", api=name, title=f"{title}（当日累计）",
                                 variant_of=node["id"], inputs=inputs, query_mode="realtime", variants=[]))
            row["variants"].append(name)
    return row, variants


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--as-of", default=date.today().isoformat(), type=date.fromisoformat)
    parser.add_argument("--output", type=Path,
                        default=Path(__file__).resolve().parents[1] / "lqw/tushare_catalog_data.json.gz")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    tree_raw = fetch(args.cache / "index.html", INDEX, args.refresh)
    tree = navigation(tree_raw)
    points = point_table(fetch(args.cache / "points.html", POINTS, args.refresh))
    leaves = [r for r in tree if r["leaf"]]
    def extract(node):
        return documents(node, fetch(args.cache / f"{node['id']}.html", node["url"], args.refresh), points)
    with ThreadPoolExecutor(max_workers=4) as pool:
        extracted = list(pool.map(extract, leaves))
    base_names = {base["api"] for base, _ in extracted}
    if len({node["id"] for node in tree}) != len(tree) or not points or not extracted:
        raise ValueError("Unexpected official navigation or permissions layout")
    entries = []
    for base, variants in extracted:
        entries.append(base)
        entries.extend(v for v in variants if v["api"] not in base_names)
    snapshot = {"as_of": str(args.as_of), "source": INDEX, "points_url": POINTS, "frequency_url": FREQUENCY,
                "products": list(dict.fromkeys(r["path"][0] for r in tree)), "groups": [r for r in tree if not r["leaf"]],
                "leaf_count": len(leaves), "entry_count": len(entries), "entries": entries}
    data = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    target = args.output.with_suffix(".part")
    target.write_bytes(gzip.compress(data, compresslevel=9, mtime=0))
    target.replace(args.output)
    print(f"{len(entries)} entries, {len(snapshot['products'])} products; SHA-256 (JSON) {hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
