"""6차 — 수급(외인·기관) 신호 × 상승률 조건 × 매매 타점 검증 (KR, 이벤트 스터디).

데이터: daily_top_liquidity(종목별 외인/기관 순매수, 일별 상위 목록) + daily_analysis(종가·거래량·MA20)
신호(6): 동시순매수 / 외인단독 / 기관단독 / 연속 2일 / 연속 3일↑ / 5일 누적 순매수 상위 10
상승률 조건(5, 신호일 기준): 없음 / 5일 ≤0% / 20일 <10% / 5일 ≥5% / 20일 ≥20%
타점(4): E0 신호 다음 날 종가 / E1 MA20 눌림(종가가 MA20 +1% 이내로 내려올 때, 5일 대기)
         / E2 거가중100선 눌림(VWMA100 위 0~3%, 5일 대기) / E3 거가중100선 돌파(5일 대기)
보유 {5, 10, 20}일 후 종가 청산, 왕복 비용 0.4% 반영. 총 6×5×4×3 = 360개.
같은 종목은 진입 후 10일간 재진입 없음.

평가: 같은 날 '수급 상위 목록 전체 종목' 평균 대비 초과수익(시장 효과 제거), z 값(우연 가능성),
      3분할 폴드, 지수 대비 초과수익.
통과 = 표본 ≥ 50, 목록 평균 대비 초과 > 0, z > 2, 폴드 3개 중 2개 이상 초과 > 0
※ 360개 중 z>2는 우연으로도 약 8개 나온다. 통과가 8개 안팎이면 우연과 구별되지 않는다.

실행: python research6.py --start 2025-01-01 --end 2026-12-31
"""
import argparse
import os
import sys

import numpy as np
import pandas as pd

HOLDS = [5, 10, 20]
WAIT = 5
COOLDOWN = 10
COST = 0.004
SIGNALS = ["동시순매수", "외인단독", "기관단독", "연속2일", "연속3일↑", "5일누적상위10"]
GAINS = ["조건없음", "5일≤0%", "20일<10%", "5일≥5%", "20일≥20%"]
ENTRIES = ["E0 다음날종가", "E1 MA20눌림", "E2 VW100눌림", "E3 VW100돌파"]


def get_client():
    from supabase import create_client
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY")
    if not url or not key:
        sys.exit("SUPABASE_URL / SUPABASE_KEY 환경변수가 필요합니다.")
    return create_client(url, key)


def fetch_all(build, page=1000):
    rows, s = [], 0
    while True:
        data = build().range(s, s + page - 1).execute().data or []
        rows.extend(data)
        if len(data) < page:
            break
        s += page
    return rows


def load(client, start, end):
    idx = pd.DataFrame(fetch_all(lambda: client.table("daily_analysis").select("price_date, close_price")
                                 .eq("ticker", "^KS11").gte("price_date", start).lte("price_date", end).order("price_date")))
    if idx.empty:
        sys.exit("^KS11 지수 데이터가 없습니다.")
    idx["price_date"] = pd.to_datetime(idx["price_date"]).dt.strftime("%Y-%m-%d")
    idx["close_price"] = pd.to_numeric(idx["close_price"], errors="coerce")
    idx = idx[idx["close_price"] > 0].drop_duplicates("price_date").sort_values("price_date").reset_index(drop=True)
    rows = []
    dates = idx["price_date"].tolist()
    print(f"📅 {len(dates)}영업일 종목 데이터 수집…")
    for i, d in enumerate(dates, 1):
        rows.extend(fetch_all(lambda d=d: client.table("daily_analysis")
                              .select("price_date, ticker, close_price, volume, ma20")
                              .eq("market", "KR").eq("price_date", d).order("ticker")))
        if i % 40 == 0:
            print(f"   … {i}/{len(dates)}")
    df = pd.DataFrame(rows)
    df["price_date"] = pd.to_datetime(df["price_date"]).dt.strftime("%Y-%m-%d")
    df["ticker"] = df["ticker"].astype(str).str.strip().str.upper()
    df = df[~df["ticker"].str.startswith("^")]
    for c in ["close_price", "volume", "ma20"]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    liq = pd.DataFrame(fetch_all(lambda: client.table("daily_top_liquidity").select("*")
                                 .gte("trade_date", start).lte("trade_date", end).order("trade_date")))
    return df, idx, liq


def build(df, idx, liq, drop_outliers=True):
    dates = idx["price_date"].tolist()
    C = df.pivot_table(index="price_date", columns="ticker", values="close_price").reindex(dates)
    C = C.where(C > 0)
    if drop_outliers:
        bad = C.pct_change().abs().gt(0.30).any()
        C = C.loc[:, ~bad]
    cols = list(C.columns)
    V = df.pivot_table(index="price_date", columns="ticker", values="volume").reindex(index=dates, columns=cols).fillna(0)
    M20 = df.pivot_table(index="price_date", columns="ticker", values="ma20").reindex(index=dates, columns=cols)
    vs = V.rolling(100).sum()
    VW = ((C * V).rolling(100).sum() / vs).where(vs > 0)
    liq = liq.copy()
    liq["trade_date"] = pd.to_datetime(liq["trade_date"]).dt.strftime("%Y-%m-%d")
    liq["ticker"] = liq["ticker"].astype(str).str.strip().str.upper()
    for c in ["foreign_net", "inst_net"]:
        liq[c] = pd.to_numeric(liq[c], errors="coerce")
    liq = liq.drop_duplicates(["trade_date", "ticker"])
    F = liq.pivot_table(index="trade_date", columns="ticker", values="foreign_net").reindex(index=dates, columns=cols)
    I = liq.pivot_table(index="trade_date", columns="ticker", values="inst_net").reindex(index=dates, columns=cols)
    return dates, C, V, M20, VW, F, I


def signals(F, I):
    listed = F.notna() & I.notna()
    f, i = F.fillna(0), I.fillna(0)
    net = f + i
    pos = (net > 0) & listed
    s = {
        "동시순매수": (f > 0) & (i > 0) & listed,
        "외인단독": (f > 0) & (i <= 0) & listed,
        "기관단독": (i > 0) & (f <= 0) & listed,
        "연속2일": pos & pos.shift(1, fill_value=False),
        "연속3일↑": pos & pos.shift(1, fill_value=False) & pos.shift(2, fill_value=False),
    }
    cum = net.rolling(5, min_periods=1).sum()
    cum = cum.where(listed & (cum > 0))
    s["5일누적상위10"] = cum.rank(axis=1, ascending=False, method="first") <= 10
    return {k: v.to_numpy(bool) for k, v in s.items()}, listed.to_numpy(bool)


def armed(S, w):
    out = S.copy()
    for j in range(1, w + 1):
        sh = np.zeros_like(S)
        sh[j:] = S[:-j]
        out |= sh
    return out


def first_entries(dec):
    """종목별로 쿨다운(COOLDOWN일) 적용해 진입 결정 (t, k) 목록 반환."""
    ts, ks = np.nonzero(dec)
    order = np.lexsort((ts, ks))
    ts, ks = ts[order], ks[order]
    keep_t, keep_k = [], []
    last_k, last_t = -1, -999
    for t, k in zip(ts, ks):
        if k != last_k:
            last_k, last_t = k, -999
        if t - last_t >= COOLDOWN:
            keep_t.append(t)
            keep_k.append(k)
            last_t = t
    return np.array(keep_t, int), np.array(keep_k, int)


def fmt(x, d=2, sign=True):
    if x is None or not np.isfinite(x):
        return "-"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def evaluate(dates, C, V, M20, VW, F, I, idx_close, n_folds=3):
    Cn = C.to_numpy(float)
    T, K = Cn.shape
    sig, listed = signals(F, I)
    Cn_, M20n, VWn = Cn, M20.to_numpy(float), VW.to_numpy(float)
    g5 = np.full_like(Cn, np.nan)
    g20 = np.full_like(Cn, np.nan)
    g5[5:] = Cn[5:] / Cn[:-5] - 1
    g20[20:] = Cn[20:] / Cn[:-20] - 1
    gain = {
        "조건없음": np.ones_like(Cn, bool),
        "5일≤0%": np.nan_to_num(g5, nan=9) <= 0,
        "20일<10%": np.nan_to_num(g20, nan=9) < 0.10,
        "5일≥5%": np.nan_to_num(g5, nan=-9) >= 0.05,
        "20일≥20%": np.nan_to_num(g20, nan=-9) >= 0.20,
    }
    near20 = (Cn <= M20n * 1.01) & (M20n > 0)
    abv = Cn > VWn
    vwpull = abv & (Cn <= VWn * 1.03)
    prev_abv = np.zeros_like(abv)
    prev_abv[1:] = abv[:-1]
    prev_vw_ok = np.zeros_like(abv)
    prev_vw_ok[1:] = np.isfinite(VWn[:-1])
    vwbrk = abv & ~prev_abv & prev_vw_ok
    ent_cond = [np.ones_like(Cn, bool), near20, vwpull, vwbrk]
    ent_wait = [0, WAIT, WAIT, WAIT]

    # 전진 수익률: 결정일 t → t+1 종가 매수, t+1+h 종가 매도
    FR, IR = {}, {}
    for h in HOLDS:
        a = np.full_like(Cn, np.nan)
        a[: T - 1 - h] = Cn[1 + h:] / Cn[1: T - h] - 1 - COST
        FR[h] = a
        ir = np.full(T, np.nan)
        ir[: T - 1 - h] = idx_close[1 + h:] / idx_close[1: T - h] - 1 - COST
        IR[h] = ir
    # 같은 날 수급 목록 전체 평균·표준편차 (결정일 기준)
    mu, sd = {}, {}
    for h in HOLDS:
        x = np.where(listed, FR[h], np.nan)
        with np.errstate(all="ignore"):
            mu[h] = np.nanmean(x, axis=1)
            sd[h] = np.nanstd(x, axis=1)

    cov = np.nonzero(listed.any(axis=1))[0]
    if len(cov) == 0:
        return None, None
    c0, c1 = cov[0], cov[-1]
    edges = np.linspace(c0, c1 + 1, n_folds + 1).astype(int)
    fold_of = np.full(T, -1)
    for f in range(n_folds):
        fold_of[edges[f]:edges[f + 1]] = f

    rows = []
    for sn in SIGNALS:
        for gn in GAINS:
            base = sig[sn] & gain[gn]
            for ei, en in enumerate(ENTRIES):
                dec = armed(base, ent_wait[ei]) & ent_cond[ei]
                dec[:c0] = False
                dec[c1 + 1:] = False
                ts, ks = first_entries(dec)
                for h in HOLDS:
                    r = FR[h][ts, ks] if len(ts) else np.array([])
                    ok = np.isfinite(r) & np.isfinite(mu[h][ts] if len(ts) else r)
                    t_, r_ = ts[ok], r[ok]
                    n = len(r_)
                    if n == 0:
                        rows.append(dict(신호=sn, 상승률=gn, 타점=en, 보유=h, n=0))
                        continue
                    ex_u = r_ - mu[h][t_]
                    ex_i = r_ - IR[h][t_]
                    var = np.nansum(np.nan_to_num(sd[h][t_]) ** 2)
                    z = ex_u.sum() / np.sqrt(var) if var > 0 else np.nan
                    fe = []
                    for f in range(n_folds):
                        m = fold_of[t_] == f
                        fe.append(ex_u[m].mean() * 100 if m.sum() >= 10 else np.nan)
                    rows.append(dict(신호=sn, 상승률=gn, 타점=en, 보유=h, n=n,
                                     평균=r_.mean() * 100, 승률=(r_ > 0).mean() * 100,
                                     초과목록=ex_u.mean() * 100, 초과지수=ex_i.mean() * 100, z=z, folds=fe))
    res = pd.DataFrame(rows)
    meta = dict(c0=c0, c1=c1, edges=edges, listed=listed, T=T, mu=mu)
    return res, meta


def is_pass(r):
    if r.get("n", 0) < 50 or not np.isfinite(r.get("z", np.nan)):
        return False
    pos = sum(1 for x in r["folds"] if np.isfinite(x) and x > 0)
    return r["초과목록"] > 0 and r["z"] > 2 and pos >= 2


def report(res, meta, dates, liq_info):
    c0, c1, listed = meta["c0"], meta["c1"], meta["listed"]
    cnt = listed.sum(axis=1)
    out = [f"## 데이터 범위",
           f"- 수급 목록(daily_top_liquidity) 있는 날: {dates[c0]} ~ {dates[c1]} ({int((cnt > 0).sum())}거래일), 하루 평균 {cnt[cnt > 0].mean():.0f}종목 (최소 {cnt[cnt > 0].min()}, 최대 {cnt.max()})",
           f"- 폴드: " + ", ".join(f"{dates[a]}~{dates[min(b, len(dates)) - 1]}" for a, b in zip(meta['edges'][:-1], meta['edges'][1:])),
           f"- 원 자료 행수: {liq_info}", ""]
    ok = res[res["n"] >= 50].copy()
    ok["pass"] = ok.apply(is_pass, axis=1)
    out.append(f"## 요약 (표본 ≥50인 설정 {len(ok)}개 / 전체 {len(res)}개, 통과 {int(ok['pass'].sum())}개 — 우연 기대치 약 {0.023 * len(ok):.0f}개)")
    out.append("")
    base = res[(res["상승률"] == "조건없음") & (res["타점"] == ENTRIES[0])]
    out.append("### 신호별 기본 성과 (상승률 조건 없음 · 다음날 종가 진입)")
    out.append("| 신호 | 보유 | n | 평균(%) | 승률(%) | 초과(목록 평균 대비 %p) | 초과(지수 대비 %p) | z | 폴드 초과 |")
    out.append("|---|---|---|---|---|---|---|---|---|")
    for _, r in base.iterrows():
        if r["n"] == 0:
            continue
        out.append(f"| {r['신호']} | {r['보유']} | {r['n']} | {fmt(r['평균'])} | {fmt(r['승률'], 0, False)} | {fmt(r['초과목록'])} | {fmt(r['초과지수'])} | {fmt(r['z'], 1)} | {' / '.join(fmt(x) for x in r['folds'])} |")
    for title, col in [("신호", "신호"), ("상승률 조건", "상승률"), ("타점", "타점"), ("보유일", "보유")]:
        out.append("")
        out.append(f"### {title}별 평균 (표본 ≥50 설정 평균)")
        out.append(f"| {title} | 설정수 | 평균 수익(%) | 평균 초과(목록 대비 %p) | 평균 초과(지수 대비 %p) | 초과>0 비율 |")
        out.append("|---|---|---|---|---|---|")
        for k, g in ok.groupby(col, sort=False):
            out.append(f"| {k} | {len(g)} | {fmt(g['평균'].mean())} | {fmt(g['초과목록'].mean())} | {fmt(g['초과지수'].mean())} | {(g['초과목록'] > 0).mean() * 100:.0f}% |")
    out.append("")
    out.append("### 상위 25개 (초과수익 순, 표본 ≥50)")
    out.append("| 신호 | 상승률 | 타점 | 보유 | n | 평균(%) | 승률(%) | 초과(목록 %p) | 초과(지수 %p) | z | 폴드 초과 | 통과 |")
    out.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for _, r in ok.sort_values("초과목록", ascending=False).head(25).iterrows():
        out.append(f"| {r['신호']} | {r['상승률']} | {r['타점']} | {r['보유']} | {r['n']} | {fmt(r['평균'])} | {fmt(r['승률'], 0, False)} | {fmt(r['초과목록'])} | {fmt(r['초과지수'])} | {fmt(r['z'], 1)} | {' / '.join(fmt(x) for x in r['folds'])} | {'✅' if r['pass'] else ''} |")
    out.append("")
    out.append("### 통과 후보")
    p = ok[ok["pass"]].sort_values("초과목록", ascending=False)
    if p.empty:
        out.append("- 없음")
    for _, r in p.iterrows():
        out.append(f"- {r['신호']} · {r['상승률']} · {r['타점']} · {r['보유']}일: n={r['n']}, 평균 {fmt(r['평균'])}%, 초과 {fmt(r['초과목록'])}%p, z {fmt(r['z'], 1)}, 폴드 {' / '.join(fmt(x) for x in r['folds'])}")
    out.append("")
    out.append("### 해석 기준")
    out.append("- 초과(목록 평균 대비) = 같은 날 수급 상위 목록 전체 종목의 평균 수익을 뺀 값. 수급 신호 자체가 목록 안에서 추가로 좋은지를 본다.")
    out.append("- 같은 날 신호가 몰리면 표본이 독립이 아니라서 z는 다소 후하게 나온다. 통과해도 후보일 뿐이다.")
    out.append("- 목록이 상위 N종목만 담고 있으면 '신호 없음'과 '목록 밖'이 구별되지 않는다(연속·누적 신호가 실제보다 적게 잡힘).")
    out.append("> 과거 성과이며 미래를 보장하지 않습니다. 투자 조언이 아닙니다.")
    return "\n".join(out), ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2025-01-01")
    ap.add_argument("--end", default="2026-12-31")
    ap.add_argument("--folds", type=int, default=3)
    ap.add_argument("--drop_outliers", action="store_true")
    a = ap.parse_args()
    client = get_client()
    df, idx, liq = load(client, a.start, a.end)
    if liq.empty:
        sys.exit("daily_top_liquidity 데이터가 없습니다.")
    dates, C, V, M20, VW, F, I = build(df, idx, liq, a.drop_outliers)
    idx_close = idx.set_index("price_date").reindex(dates)["close_price"].to_numpy(float)
    res, meta = evaluate(dates, C, V, M20, VW, F, I, idx_close, a.folds)
    if res is None:
        sys.exit("수급 목록과 종목 데이터가 겹치는 날이 없습니다.")
    md, ok = report(res, meta, dates, f"{len(liq):,}")
    md = "# Quant Alpha 6차 — 수급 신호 × 상승률 × 매매 타점 (KR, 360개 사전 고정)\n\n" + md
    print(md)
    os.makedirs("research6_out", exist_ok=True)
    open("research6_out/summary.md", "w", encoding="utf-8").write(md)
    res.drop(columns=["folds"]).to_csv("research6_out/all_candidates.csv", index=False, encoding="utf-8-sig")
    step = os.environ.get("GITHUB_STEP_SUMMARY")
    if step:
        with open(step, "a", encoding="utf-8") as f:
            f.write(md)


if __name__ == "__main__":
    main()
