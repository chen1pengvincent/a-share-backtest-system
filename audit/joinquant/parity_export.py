# -*- coding: utf-8 -*-
"""JQ parity export v2: tolerant per-batch prices, daily circ_mv, dividends via finance API."""
import json, time, traceback
import pandas as pd
from jqdata import *
import jqdata

CODES = [
    "000001.SZ", "000019.SZ", "000038.SZ", "000065.SZ", "000158.SZ", "000412.SZ", "000501.SZ", "000520.SZ",
    "000538.SZ", "000556.SZ", "000576.SZ", "000597.SZ", "000617.SZ", "000637.SZ", "000667.SZ", "000687.SZ",
    "000709.SZ", "000729.SZ", "000758.SZ", "000785.SZ", "000805.SZ", "000826.SZ", "000858.SZ", "000886.SZ",
    "000909.SZ", "000929.SZ", "000957.SZ", "000977.SZ", "001201.SZ", "001221.SZ", "001248.SZ", "001285.SZ",
    "001317.SZ", "001356.SZ", "001388.SZ", "002004.SZ", "002022.SZ", "002040.SZ", "002058.SZ", "002076.SZ",
    "002094.SZ", "002112.SZ", "002130.SZ", "002148.SZ", "002166.SZ", "002184.SZ", "002202.SZ", "002220.SZ",
    "002238.SZ", "002256.SZ", "002275.SZ", "002293.SZ", "002311.SZ", "002329.SZ", "002347.SZ", "002365.SZ",
    "002383.SZ", "002401.SZ", "002419.SZ", "002437.SZ", "002455.SZ", "002473.SZ", "002491.SZ", "002509.SZ",
    "002528.SZ", "002546.SZ", "002564.SZ", "002582.SZ", "002600.SZ", "002618.SZ", "002636.SZ", "002654.SZ",
    "002672.SZ", "002690.SZ", "002709.SZ", "002729.SZ", "002748.SZ", "002768.SZ", "002787.SZ", "002807.SZ",
    "002826.SZ", "002846.SZ", "002865.SZ", "002884.SZ", "002903.SZ", "002923.SZ", "002943.SZ", "002963.SZ",
    "002983.SZ", "003002.SZ", "003021.SZ", "003041.SZ", "300015.SZ", "300033.SZ", "300051.SZ", "300070.SZ",
    "300088.SZ", "300106.SZ", "300125.SZ", "300143.SZ", "300161.SZ", "300179.SZ", "300197.SZ", "300215.SZ",
    "300233.SZ", "300251.SZ", "300269.SZ", "300287.SZ", "300305.SZ", "300323.SZ", "300341.SZ", "300359.SZ",
    "300378.SZ", "300396.SZ", "300414.SZ", "300432.SZ", "300450.SZ", "300468.SZ", "300486.SZ", "300504.SZ",
    "300522.SZ", "300541.SZ", "300560.SZ", "300579.SZ", "300597.SZ", "300615.SZ", "300633.SZ", "300652.SZ",
    "300670.SZ", "300688.SZ", "300707.SZ", "300726.SZ", "300747.SZ", "300767.SZ", "300785.SZ", "300804.SZ",
    "300822.SZ", "300840.SZ", "300858.SZ", "300877.SZ", "300895.SZ", "300913.SZ", "300933.SZ", "300953.SZ",
    "300972.SZ", "300991.SZ", "301009.SZ", "301028.SZ", "301048.SZ", "301068.SZ", "301088.SZ", "301108.SZ",
    "301128.SZ", "301155.SZ", "301175.SZ", "301195.SZ", "301215.SZ", "301234.SZ", "301263.SZ", "301285.SZ",
    "301305.SZ", "301323.SZ", "301353.SZ", "301373.SZ", "301396.SZ", "301468.SZ", "301510.SZ", "301536.SZ",
    "301569.SZ", "301596.SZ", "301628.SZ", "301677.SZ", "600001.SH", "600021.SH", "600050.SH", "600068.SH",
    "600086.SH", "600104.SH", "600122.SH", "600145.SH", "600166.SH", "600185.SH", "600205.SH", "600225.SH",
    "600243.SH", "600265.SH", "600284.SH", "600303.SH", "600323.SH", "600346.SH", "600367.SH", "600387.SH",
    "600409.SH", "600438.SH", "600469.SH", "600491.SH", "600512.SH", "600532.SH", "600555.SH", "600575.SH",
    "600593.SH", "600611.SH", "600629.SH", "600647.SH", "600665.SH", "600683.SH", "600701.SH", "600719.SH",
    "600737.SH", "600755.SH", "600773.SH", "600791.SH", "600809.SH", "600827.SH", "600845.SH", "600864.SH",
    "600882.SH", "600900.SH", "600935.SH", "600970.SH", "600990.SH", "601010.SH", "601066.SH", "601112.SH",
    "601162.SH", "601222.SH", "601326.SH", "601512.SH", "601606.SH", "601678.SH", "601798.SH", "601869.SH",
    "601921.SH", "601990.SH", "603010.SH", "603029.SH", "603051.SH", "603071.SH", "603091.SH", "603111.SH",
    "603130.SH", "603161.SH", "603181.SH", "603200.SH", "603219.SH", "603239.SH", "603275.SH", "603297.SH",
    "603318.SH", "603336.SH", "603363.SH", "603386.SH", "603416.SH", "603499.SH", "603533.SH", "603580.SH",
    "603607.SH", "603637.SH", "603669.SH", "603698.SH", "603725.SH", "603776.SH", "603810.SH", "603843.SH",
    "603880.SH", "603903.SH", "603936.SH", "603976.SH", "603997.SH", "605056.SH", "605116.SH", "605178.SH",
    "605268.SH", "605339.SH", "605566.SH", "688011.SH", "688031.SH", "688055.SH", "688075.SH", "688093.SH",
    "688113.SH", "688132.SH", "688157.SH", "688177.SH", "688196.SH", "688216.SH", "688235.SH", "688260.SH",
    "688281.SH", "688301.SH", "688320.SH", "688339.SH", "688363.SH", "688383.SH", "688409.SH", "688450.SH",
    "688496.SH", "688517.SH", "688543.SH", "688566.SH",
]

START, END = "2022-06-01", "2026-09-30"
MV_START = "2023-05-01"
FIELDS = ["open", "close", "high", "low", "volume", "money",
          "high_limit", "low_limit", "paused"]
t0 = time.time()
meta = {"start": START, "end": END, "codes_requested": len(CODES)}

def jq(c):
    return c[:-3] + (".XSHG" if c.endswith(".SH") else ".XSHE")

def note(m):
    print("[%6.1fs] %s" % (time.time() - t0, m), flush=True)

ALL = [jq(c) for c in CODES]

def fetch_group(group):
    for fq in (None,):
        df = get_price(group, start_date=START, end_date=END, frequency="daily",
                       fields=FIELDS, skip_paused=False, panel=False, fq=fq)
        return df.rename(columns={"time": "date"})
    return None

frames, good, bad = [], [], []
for i in range(0, len(ALL), 25):
    group = ALL[i:i + 25]
    try:
        frames.append(fetch_group(group))
        good.extend(group)
    except Exception:
        for one in group:
            try:
                frames.append(fetch_group([one]))
                good.append(one)
            except Exception as exc:
                bad.append((one, repr(exc)[:80]))
    note("prices batch %d/%d ok=%d bad=%d" % (i // 25 + 1, (len(ALL) + 24) // 25, len(good), len(bad)))

px = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
meta["px_rows"] = int(len(px))
meta["codes_ok"] = len(good)
meta["codes_bad"] = bad
note("raw bars %s" % (px.shape,))

pre_frames = []
for i in range(0, len(good), 25):
    group = good[i:i + 25]
    try:
        p = get_price(group, start_date=START, end_date=END, frequency="daily",
                      fields=["close"], skip_paused=False, panel=False, fq="pre")
        pre_frames.append(p.rename(columns={"time": "date", "close": "pre_close_adj"}))
    except Exception:
        for one in group:
            try:
                p = get_price([one], start_date=START, end_date=END, frequency="daily",
                              fields=["close"], skip_paused=False, panel=False, fq="pre")
                pre_frames.append(p.rename(columns={"time": "date", "close": "pre_close_adj"}))
            except Exception:
                pass
    note("pre batch %d" % (i // 25 + 1))
pre = pd.concat(pre_frames, ignore_index=True)
px = px.merge(pre, on=["date", "code"], how="left")
px.to_csv("parity_px.csv", index=False)
note("merged px %s" % (px.shape,))

try:
    st = get_extras("is_st", good, START, END, df=True)
    stl = st.stack().reset_index()
    stl.columns = ["date", "code", "is_st"]
    stl["date"] = pd.to_datetime(stl["date"]).dt.strftime("%Y-%m-%d")
    stl.to_csv("parity_st.csv", index=False)
    meta["st_rows"] = int(len(stl))
    note("st %s" % (stl.shape,))
except Exception as exc:
    meta["st_error"] = repr(exc)
    note("st FAILED %r" % (exc,))

dates = sorted(pd.to_datetime(px["date"]).dt.strftime("%Y-%m-%d").unique())
mdates = [d for d in dates if d >= MV_START]
mv_frames = []
for k, d in enumerate(mdates):
    try:
        q = query(valuation.code, valuation.circulating_market_cap).filter(valuation.code.in_(good))
        mv = get_fundamentals(q, date=d)
        if mv is not None and len(mv):
            mv = mv.copy(); mv["date"] = d
            mv_frames.append(mv)
    except Exception:
        pass
    if k % 100 == 0:
        note("mv %d/%d" % (k, len(mdates)))
if mv_frames:
    mvall = pd.concat(mv_frames, ignore_index=True)
    mvall["circ_mv_yuan"] = mvall["circulating_market_cap"].astype(float) * 1e4
    mvall[["date", "code", "circ_mv_yuan"]].to_csv("parity_mv.csv", index=False)
    meta["mv_rows"] = int(len(mvall))
    note("mv %s" % (mvall.shape,))

try:
    dq = query(jqdata.finance.STK_XR_XD).filter(jqdata.finance.STK_XR_XD.code.in_(good))
    dv = jqdata.finance.run_query(dq)
    dv = dv.copy()
    dv["exer_date"] = pd.to_datetime(dv["exer_date"]).dt.strftime("%Y-%m-%d")
    dv = dv[(dv["exer_date"] >= START) & (dv["exer_date"] <= END)]
    dv.to_csv("parity_div.csv", index=False)
    meta["div_rows"] = int(len(dv))
    note("div %s" % (dv.shape,))
except Exception as exc:
    meta["div_error"] = repr(exc)
    note("div FAILED %r" % (exc,))

json.dump(meta, open("parity_meta.json", "w"), ensure_ascii=False, indent=1, default=str)
note("META " + json.dumps(meta, ensure_ascii=False)[:600])
print("PARITY_DONE", flush=True)
