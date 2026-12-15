
"""NSE EOD scanner: fetch Bhavcopy -> indicators -> scans -> site/data.json + site/charts/*.json"""
import os, re, io, sys, json, time, datetime as dt
import numpy as np, pandas as pd, requests
from zoneinfo import ZoneInfo

HIST, MCAP, OUT = "data/history3.csv.gz", "mcap.csv", "site"
KEEP_DAYS = 830

BASE = dict(runup=.50, depth=.35, min_days=15, max_days=120, near=.10, tight=.80)

SECTOR_LISTS = [
    "ind_nifty500list",
    "ind_niftymicrocap250_list",
    "ind_niftytotalmarket_list"
]

GROUPS = {
    "PSU Bank": "ind_niftypsubanklist",
    "Private Bank": "ind_niftyprivatebanklist",
    "Bank": "ind_niftybanklist",
    "Financial Services": "ind_niftyfinancelist",
    "IT": "ind_niftyitlist",
    "Pharma": "ind_niftypharmalist",
    "Healthcare": "ind_niftyhealthcarelist",
    "Auto": "ind_niftyautolist",
    "FMCG": "ind_niftyfmcglist",
    "Metal": "ind_niftymetallist",
    "Media": "ind_niftymedialist",
    "Realty": "ind_niftyrealtylist",
    "Oil & Gas": "ind_niftyoilgaslist",
    "Consumer Durables": "ind_niftyconsumerdurableslist",
    "PSE (govt companies)": "ind_niftypselist",
    "Energy": "ind_niftyenergylist",
    "Infrastructure": "ind_niftyinfralist",
    "Defence": "ind_niftyindiadefencelist"
}

VD = dict(green=50, red=35, days=5)

SECJ, SECCSV = "data/sectors.json", "sectors.csv"
UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.nseindia.com/"}
URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{}.csv"
COLS = ["date", "symbol", "open", "high", "low", "close", "prev", "vol"]


class Blocked(Exception):
    pass


def fetch_day(d):
    try:
        r = requests.get(
            URL.format(d.strftime("%d%m%Y")),
            headers=UA,
            timeout=15
        )
    except requests.RequestException as ex:
        raise Blocked(str(ex)[:150])

    if r.status_code in (401, 403, 429):
        raise Blocked(f"HTTP {r.status_code}")

    if r.status_code != 200 or len(r.content) < 1000:
        return None

    df = pd.read_csv(io.StringIO(r.text), skipinitialspace=True)
    df.columns = df.columns.str.strip()

    df = df[df["SERIES"].str.strip().isin(["EQ", "BE"])]

    o = pd.DataFrame({
        "date": d.isoformat(),
        "symbol": df["SYMBOL"].str.strip(),
        "open": df["OPEN_PRICE"],
        "high": df["HIGH_PRICE"],
        "low": df["LOW_PRICE"],
        "close": df["CLOSE_PRICE"],
        "prev": df["PREV_CLOSE"],
        "vol": df["TTL_TRD_QNTY"]
    })

    o[COLS[2:]] = o[COLS[2:]].apply(
        pd.to_numeric,
        errors="coerce"
    )

    return o.dropna()


def update():
    os.makedirs("data", exist_ok=True)

    hist = (
        pd.read_csv(HIST)
        if os.path.exists(HIST)
        else pd.DataFrame(columns=COLS)
    )

    # Always use Indian calendar date, not GitHub runner UTC date.
    today = dt.datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).date()

    d = (
        dt.date.fromisoformat(hist["date"].max()) + dt.timedelta(days=1)
        if len(hist)
        else today - dt.timedelta(days=800)
    )

    new, fails = [], 0

    while d <= today:

        if d.weekday() < 5:
            try:
                x = fetch_day(d)
                fails = 0

            except Blocked as ex:
                fails += 1
                print(d, "FAILED:", ex, flush=True)

                if fails >= 5:
                    sys.exit(
                        "NSE is not reachable from this server "
                        "(5 failures in a row): " + str(ex)
                    )

                x = None

            if x is not None:
                new.append(x)

            print(
                d,
                "ok" if x is not None else "no file",
                flush=True
            )

            time.sleep(0.4)

        d += dt.timedelta(days=1)

    if new:
        hist = pd.concat([hist] + new)

    if not len(hist):
        sys.exit("No data downloaded.")

    hist = hist.drop_duplicates(["date", "symbol"])

    hist = hist[
        hist["date"] >= (
            today - dt.timedelta(days=KEEP_DAYS)
        ).isoformat()
    ]

    # Save successfully retrieved historical data first.
    # This prevents repeated historical downloads on subsequent runs.
    hist.to_csv(
        HIST,
        index=False,
        compression="gzip"
    )

    # Do not generate or deploy an outdated scan on a weekday
    # until today's NSE Bhavcopy becomes available.
    if today.weekday() < 5:
        latest = pd.to_datetime(hist["date"]).max().date()

        if latest < today:
            sys.exit(
                f"No EOD Bhavcopy available for {today}. "
                f"Latest available data: {latest}. "
                "Skipping deployment. The next scheduled run will retry."
            )

    return hist


EQL = "data/equity_list.csv"


def nse_list(name):
    try:
        r = requests.get(
            f"https://nsearchives.nseindia.com/content/indices/{name}.csv",
            headers=UA,
            timeout=20
        )

        if r.status_code == 200 and len(r.content) > 500:
            df = pd.read_csv(io.StringIO(r.text))
            df.columns = df.columns.str.strip()
            return df

    except Exception:
        pass

    return None


def sector_map():
    """symbol -> {"s": sector, "g": [groups]}"""

    m = json.load(open(SECJ)) if os.path.exists(SECJ) else {}

    if not m or time.time() - os.path.getmtime(SECJ) > 7 * 86400:

        new, ok = {}, 0

        for name in SECTOR_LISTS:
            df = nse_list(name)

            if df is not None and {"Symbol", "Industry"} <= set(df.columns):
                ok += 1

                for sym, ind in zip(
                    df["Symbol"].str.strip(),
                    df["Industry"].astype(str).str.strip()
                ):
                    new.setdefault(sym, {"s": ind, "g": []})

        for g, name in GROUPS.items():
            df = nse_list(name)

            if df is not None and "Symbol" in df.columns:
                ok += 1

                for sym in df["Symbol"].str.strip():
                    new.setdefault(
                        sym,
                        {"s": None, "g": []}
                    )["g"].append(g)

        print(
            "sector lists loaded:",
            ok,
            "| stocks tagged:",
            len(new)
        )

        if new:
            m = new
            json.dump(m, open(SECJ, "w"))

    if os.path.exists(SECCSV):
        o = pd.read_csv(SECCSV)
        o.columns = o.columns.str.strip().str.lower()

        for _, w in o.iterrows():
            e = m.setdefault(
                str(w["symbol"]).strip(),
                {"s": None, "g": []}
            )

            if pd.notna(w.get("sector")):
                e["s"] = str(w["sector"]).strip()

            if "group" in o.columns and pd.notna(w.get("group")):
                e["g"] = sorted(
                    set(e["g"] + [str(w["group"]).strip()])
                )

    return m


YCACHE, YBUDGET = "data/sectors_yahoo.json", 200


def nse_style(sec, ind):
    """Map Yahoo sector/industry to closest NSE-style sector."""

    ind = (ind or "").lower()
    has = lambda *w: any(x in ind for x in w)

    if sec == "Technology":
        return "Information Technology"

    if sec == "Healthcare":
        return "Healthcare"

    if sec == "Financial Services":
        return "Financial Services"

    if sec == "Industrials":
        return (
            "Services"
            if has("airline", "logistic", "freight", "staffing",
                   "shipping", "marine", "railroad", "trucking",
                   "airport", "consulting", "rental", "waste")
            else "Construction"
            if has("engineering", "construction")
            else "Capital Goods"
        )

    if sec == "Basic Materials":
        if has("steel", "aluminum", "copper", "gold",
               "silver", "metal", "coal"):
            return "Metals & Mining"

        if has("building materials"):
            return "Construction Materials"

        if has("paper", "lumber"):
            return "Forest Materials"

        return "Chemicals"

    if sec == "Consumer Cyclical":
        if has("auto"):
            return "Automobile and Auto Components"

        if has("apparel", "textile", "footwear", "luxury"):
            return "Textiles"

        if has("residential construction"):
            return "Realty"

        if has("furnishings", "appliances", "leisure"):
            return "Consumer Durables"

        return "Consumer Services"

    if sec == "Consumer Defensive":
        return (
            "Consumer Services"
            if has("education", "discount stores", "grocery")
            else "Fast Moving Consumer Goods"
        )

    if sec == "Energy":
        return "Oil Gas & Consumable Fuels"

    if sec == "Utilities":
        return "Power"

    if sec == "Real Estate":
        return "Realty"

    if sec == "Communication Services":
        return (
            "Telecommunication"
            if has("telecom")
            else "Media Entertainment & Publication"
        )

    return None


def yahoo_fill(symbols):
    """Sector lookup for stocks not covered by NSE lists."""

    cache = json.load(open(YCACHE)) if os.path.exists(YCACHE) else {}

    todo = [x for x in symbols if x not in cache][:YBUDGET]

    if todo:
        try:
            try:
                import yfinance as yf

            except ImportError:
                import subprocess

                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "yfinance"],
                    check=False
                )

                import yfinance as yf

        except Exception as ex:
            print("yfinance unavailable:", str(ex)[:100])
            return cache

        fails = 0

        for x in todo:
            try:
                info = yf.Ticker(x + ".NS").get_info() or {}

                cache[x] = [
                    info.get("sector"),
                    info.get("industry")
                ]

                fails = 0

            except Exception as ex:
                fails += 1

                if fails >= 8:
                    print(
                        "Yahoo is not answering, stopping for this run:",
                        str(ex)[:100]
                    )
                    break

            time.sleep(0.3)

        json.dump(cache, open(YCACHE, "w"))

    print(
        "yahoo sectors cached:",
        sum(1 for v in cache.values() if v[0]),
        "| still to look up:",
        len([x for x in symbols if x not in cache])
    )

    return cache


def equity_symbols():
    """NSE equity list; keep ISINs starting INE."""

    try:
        r = requests.get(
            "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
            headers=UA,
            timeout=20
        )

        if r.status_code == 200 and len(r.content) > 10000:
            open(EQL, "wb").write(r.content)

    except requests.RequestException:
        pass

    if not os.path.exists(EQL):
        return None

    df = pd.read_csv(EQL, skipinitialspace=True)
    df.columns = df.columns.str.strip()

    out = set(
        df.loc[
            df["ISIN NUMBER"].astype(str).str.startswith("INE"),
            "SYMBOL"
        ].str.strip()
    )

    return out if len(out) > 1000 else None


def run(h):

    W = lambda c: h.pivot(
        index="date",
        columns="symbol",
        values=c
    ).sort_index()

    C, O, Hi, L, V, P = (
        W(c) for c in ("close", "open", "high", "low", "vol", "prev")
    )

    nb = C.notna().sum()
    ok = nb >= 25

    eq = equity_symbols()

    if eq:
        ok &= pd.Series(C.columns.isin(eq), index=C.columns)
    else:
        print("WARNING: equity list unavailable, ETFs not removed")

    excl = {
        x: "under 25 days of history (very recent listing)"
        for x in ok.index[nb < 60]
    }

    if eq:
        excl.update({
            x: "not a regular share in NSE's equity list (ETF/fund, or list out of date)"
            for x in ok.index
            if x not in eq and nb[x] >= 25
        })

    C, O, Hi, L, V, P = (
        x.loc[:, ok] for x in (C, O, Hi, L, V, P)
    )

    # Back-adjust for splits / bonus / demergers.

    fn = P / C.shift(1)

    fn = (
        fn.where((fn - 1).abs() > .03, 1)
        .where((fn > .1) & (fn < 10), 1)
        .fillna(1)
    )

    ratio = C / C.shift(1)
    vr = V / V.shift(1).rolling(5, min_periods=3).mean()

    ext = (
        ((ratio < .78) | ((ratio > 1.28) & (vr < .8)))
        & (fn == 1)
    ).to_numpy()

    f2 = np.ones(ratio.shape)

    ti, si = np.nonzero(ext)

    if len(ti):
        STD = np.array([
            1/2, 1/3, 1/4, 1/5, 1/6, 1/8, 1/10,
            2/3, 3/4, 2/5, 3/5, 2, 3, 4, 5, 6, 8, 10
        ])

        r = ratio.to_numpy()[ti, si]
        k = np.abs(r[:, None] / STD[None, :] - 1)

        bi = k.argmin(axis=1)
        near = k[np.arange(len(r)), bi] < .04

        f2[ti, si] = np.where(
            near,
            STD[bi],
            np.where(r < 1, r, 1.0)
        )

    f = fn.where(
        fn != 1,
        pd.DataFrame(f2, index=C.index, columns=C.columns)
    )

    f.loc[:, (f != 1).sum() > 6] = 1

    nadj = (f != 1).sum().astype(int)

    print(
        "price adjustments:",
        int(nadj.sum()),
        "events on",
        int((nadj > 0).sum()),
        "stocks",
        "| via NSE previous close:",
        int((fn != 1).to_numpy().sum()),
        "| from price gaps:",
        int((f2 != 1).sum())
    )

    m = f.iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1)

    O, Hi, L, C, P = (x * m for x in (O, Hi, L, C, P))
    V = V / m

    young = nb.reindex(C.columns) < 200

    e = {
        n: C.ewm(span=n, adjust=False).mean()
        for n in (10, 20, 21, 50, 200)
    }

    d = C.diff()

    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()

    rsi = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    rsima = rsi.rolling(14).mean()

    v9, v20, v50 = (
        V.rolling(n, min_periods=mp).mean()
        for n, mp in ((9, 6), (20, 14), (50, 20))
    )

    rng = Hi - L

    hi60 = Hi.rolling(60, min_periods=20).max().shift(1)
    hi250 = Hi.rolling(250, min_periods=20).max()
    lo250 = L.rolling(250, min_periods=20).min()

    mc = pd.Series(np.nan, index=C.columns)

    has_mc = os.path.exists(MCAP)

    if has_mc:
        mc = pd.read_csv(MCAP).set_index("symbol")["mcap_cr"].reindex(C.columns)

    spike = pd.DataFrame(False, index=C.index, columns=C.columns)

    for n in range(2, 7):
        spike |= (
            (C.shift(n) > C.shift(n + 1) * 1.05)
            & (V.shift(n) > v20.shift(n + 1) * 1.8)
        )

    TC = {
        "close>EMA21": C > e[21],
        "EMA21>EMA50": e[21] > e[50],
        "EMA50>EMA200": (e[50] > e[200]) | young,
        "close>96% of 60d high": C > hi60 * .96,
        "range<65% of 20d avg range":
            rng < rng.rolling(20, min_periods=14).mean() * .65,
        "volume>1 lakh": V > 1e5
    }

    PC = {
        "close>EMA10": C > e[10],
        "close>EMA20": C > e[20],
        "close>EMA50": C > e[50],
        "close>EMA200": (C > e[200]) | young,
        "EMA10>EMA20": e[10] > e[20],
        "close<125% of EMA20": C < e[20] * 1.25,
        "RSI>52": rsi > 52,
        "close>72% of 250d high": C > hi250 * .72,
        "volume<1.2x 9d avg": V < v9 * 1.2,
        "50d avg turnover>2Cr": v50 * C > 2e7,
        "5% up day on 1.8x vol, 2-6 days ago": spike
    }

    if has_mc:
        TC["mcap>3000Cr"] = PC["mcap>3000Cr"] = None

    def verdict(CD):
        last = pd.DataFrame({
            k: (
                mc > 3000
                if v is None
                else v.iloc[-1]
                if isinstance(v, pd.DataFrame)
                else v
            )
            for k, v in CD.items()
        }).fillna(False).astype(bool)

        return (
            last.all(axis=1),
            last.apply(
                lambda r: [k for k in last.columns if not r[k]],
                axis=1
            )
        )

    tight, tf = verdict(TC)
    patti, pf = verdict(PC)

    # Scanner 3: base after a big run-up.

    B, W = BASE, 180

    R10 = rng.rolling(10, min_periods=8).mean()
    R30 = rng.rolling(30, min_periods=20).mean()

    A50, E2150, VL = C > e[50], e[21] > e[50], V > 1e5

    def base_at(t):
        """Base-after-run-up conditions using first t rows."""

        Hw = Hi.iloc[max(0, t - W):t].to_numpy(float)
        Lw = L.iloc[max(0, t - W):t].to_numpy(float)

        with np.errstate(all="ignore"):

            cm = np.fmin.accumulate(
                np.where(np.isnan(Lw), np.inf, Lw),
                axis=0
            )

            ratio = np.where(
                np.isnan(Hw) | np.isinf(cm),
                0,
                Hw / cm
            )

            pk = ratio.argmax(axis=0)

            Hp = Hw[pk, np.arange(Hw.shape[1])]

            after = np.arange(Hw.shape[0])[:, None] > pk[None, :]

            blow = np.where(
                after,
                np.where(np.isnan(Lw), np.inf, Lw),
                np.inf
            ).min(axis=0)

            dep = np.where(
                np.isinf(blow),
                np.nan,
                (Hp - blow) / Hp
            )

        S = lambda x: pd.Series(x, index=C.columns)

        ru, dsp, Hp, dep = (
            S(ratio.max(axis=0) - 1),
            S(Hw.shape[0] - 1 - pk),
            S(Hp),
            S(dep)
        )

        Q = {
            f"prior run-up>={B['runup']:.0%}": ru >= B["runup"],

            f"peak {B['min_days']}-{B['max_days']} days ago":
                (dsp >= B["min_days"]) & (dsp <= B["max_days"]),

            f"base depth<={B['depth']:.0%}": dep <= B["depth"],

            f"close within {B['near']:.0%} of peak":
                C.iloc[t - 1] >= (1 - B["near"]) * Hp,

            f"10d range<={B['tight']:.0%} of 30d avg":
                R10.iloc[t - 1] <= B["tight"] * R30.iloc[t - 1],

            "close>EMA50": A50.iloc[t - 1],
            "EMA21>EMA50": E2150.iloc[t - 1],
            "volume>1 lakh": VL.iloc[t - 1]
        }

        return Q, ru, dsp, dep, Hp

    QC, runup, dsp, depth, Hpk = base_at(len(C))

    base, bf = verdict(QC)

    # Scan-hit history.

    hist_of = lambda CD: pd.DataFrame(
        np.logical_and.reduce([
            v.to_numpy(bool)
            for v in CD.values()
            if v is not None
        ]),
        index=C.index,
        columns=C.columns
    )

    starts = lambda hit: hit & ~hit.shift(1, fill_value=False)

    ts = range(max(30, len(C) - 119), len(C) + 1)

    bh = pd.DataFrame(
        np.array([
            np.logical_and.reduce([
                v.to_numpy(bool)
                for v in base_at(t)[0].values()
            ])
            for t in ts
        ]),
        index=[C.index[t - 1] for t in ts],
        columns=C.columns
    )

    mk = {
        "T": starts(hist_of(TC)).iloc[-260:],
        "P": starts(hist_of(PC)).iloc[-260:],
        "B": starts(bh)
    }

    # Relative strength.

    r = lambda n: C / C.shift(n) - 1

    score = (
        .4 * r(63)
        + .2 * r(126)
        + .2 * r(189)
        + .2 * r(252)
    )

    rank = (score.rank(axis=1, pct=True) * 98 + 1).round()

    hist_rank = [
        rank.iloc[-k] if len(rank) >= k
        else rank.iloc[0] * np.nan
        for k in (31, 16, 6, 1)
    ]

    r63 = r(63).iloc[-1]

    # Stage 2.

    s50, s150, s200 = (
        C.rolling(n).mean()
        for n in (50, 150, 200)
    )

    st2 = sum(
        x.iloc[-1].astype(int)
        for x in (
            C > s150,
            C > s200,
            s150 > s200,
            s200 > s200.shift(21),
            s50 > s150,
            C >= lo250 * 1.3,
            C >= hi250 * .75
        )
    )

    st2 = st2.where(~young)

    brk = (
        (C > Hi.rolling(20).max().shift(1))
        & (V > v20 * 1.5)
    ).astype(float)

    bo = brk.rolling(5).max().iloc[-1] == 1

    s = (e[10] > e[20]).astype(int)
    cs = s.cumsum()

    cross = (
        cs - cs.where(s == 0).ffill().fillna(0)
    ).iloc[-1]

    bg, bv, bd = (
        pd.Series(np.nan, index=C.columns)
        for _ in range(3)
    )

    for k in range(6, 1, -1):

        hit = (
            (
                C.shift(k) > C.shift(k + 1) * 1.05
            )
            & (
                V.shift(k) > v20.shift(k + 1) * 1.8
            )
        ).iloc[-1]

        bg = bg.where(
            ~hit,
            (C.shift(k) / C.shift(k + 1) - 1).iloc[-1] * 100
        )

        bv = bv.where(
            ~hit,
            (V.shift(k) / v20.shift(k + 1)).iloc[-1]
        )

        bd = bd.where(~hit, k)

    l1 = lambda x: x.iloc[-1]

    mv = C / C.shift(1) - 1

    use_min = mv.min().abs() > mv.max()

    big = mv.min().where(use_min, mv.max()) * 100
    bigd = mv.idxmin().where(use_min, mv.idxmax())

    # Pivot and base low.

    H60 = Hi.iloc[-60:].to_numpy(float)
    L60 = L.iloc[-60:].to_numpy(float)

    with np.errstate(all="ignore"):

        k6 = np.where(
            np.isnan(H60),
            -np.inf,
            H60
        ).argmax(axis=0)

        pv6 = H60[k6, np.arange(H60.shape[1])]

        nn = np.maximum(
            H60.shape[0] - 1 - k6,
            10
        )

        lm = (
            np.arange(H60.shape[0])[:, None]
            >= (H60.shape[0] - 1 - nn)[None, :]
        )

        sl6 = np.where(
            lm & ~np.isnan(L60),
            L60,
            np.inf
        ).min(axis=0)

    pv = pd.Series(pv6, index=C.columns)

    sl = pd.Series(
        np.where(np.isinf(sl6), np.nan, sl6),
        index=C.columns
    )

    pv, sl = (
        pv.where(~base, Hpk),
        sl.where(~base | depth.isna(), Hpk * (1 - depth))
    )

    sm = sector_map()

    need = [
        x
        for x in (v50 * C).iloc[-1].sort_values(
            ascending=False
        ).index
        if not (sm.get(x) or {}).get("s")
    ]

    yc = yahoo_fill(need)

    for x in need:
        if yc.get(x) and yc[x][0]:
            sm.setdefault(
                x,
                {"s": None, "g": []}
            )["s"] = nse_style(*yc[x]) or yc[x][0]

    df = pd.DataFrame({

        "c": l1(C),
        "chg": (l1(C) / l1(P) - 1) * 100,
        "rsi": l1(rsi),
        "rsi_ma": l1(rsima),
        "vx": l1(V / v9),
        "gap": (l1(O) / l1(P) - 1) * 100,
        "hi52": (l1(C) / l1(hi250) - 1) * 100,
        "e20p": (l1(C) / l1(e[20]) - 1) * 100,
        "cross": cross,

        "aligned": (
            (e[10] > e[20])
            & (e[20] > e[50])
            & (e[50] > e[200])
        ).iloc[-1],

        "rs": l1(rank),
        "rs30": hist_rank[0],
        "rs15": hist_rank[1],
        "rs5": hist_rank[2],

        "rsm": (r63 - r63.median()) * 100,
        "st2": st2,
        "bo": bo,

        "tight": tight,
        "patti": patti,
        "tf": tf,
        "pf": pf,

        "base": base,
        "bf": bf,
        "ru": runup * 100,
        "bdy": dsp,
        "bdp": depth * 100,
        "pk": (l1(C) / Hpk - 1) * 100,

        "mc": mc,
        "to": l1(v50 * C) / 1e7,
        "nadj": nadj,

        "pv": pv,
        "sl": sl,

        "a50": l1(C > e[50]),
        "a200": l1(C > e[200]).where(~young),

        "r1m": (l1(C) / C.iloc[-22] - 1) * 100,

        "sec": pd.Series(
            [sm.get(x, {}).get("s") for x in C.columns],
            index=C.columns
        ),

        "grp": pd.Series(
            [sm.get(x, {}).get("g", []) for x in C.columns],
            index=C.columns
        ),

        "e200": l1(e[200]),
        "adj": m.iloc[0],
        "mdd": big,
        "mdt": bigd,
        "bars": nb.reindex(C.columns),
        "h250": l1(hi250),
        "bog": bg,
        "bov": bv,
        "bod": bd
    })

    df = (
        df[l1(C).notna()]
        .round(2)
        .reset_index()
        .rename(columns={"symbol": "sym"})
    )

    # Market health.

    n = C.notna().sum(axis=1)
    pc = lambda m: m.sum(axis=1) / n * 100

    M = {
        "Advance / decline":
            ((d > 0).sum(axis=1) - (d < 0).sum(axis=1)) / n * 100,

        "Above 20 EMA": pc(C > e[20]),
        "Above 50 EMA": pc(C > e[50]),
        "Above 200 EMA": pc(C > e[200]),
        "RSI above 60": pc(rsi > 60),
        "Near 52-week high": pc(C >= hi250 * .9),
        "Recent breakout":
            brk.rolling(5).max().sum(axis=1) / n * 100
    }

    health = [
        {
            "k": k,
            "v": round(x.iloc[-1], 1),
            "d": round(x.iloc[-1] - x.iloc[-2], 1),
            "h": x.iloc[-120:].round(1).ffill().fillna(0).tolist()
        }
        for k, x in M.items()
    ]

    # Market breadth.

    LQ = (v50 * C >= 5e7) & C.notna()

    Tn, Pn = hist_of(TC), hist_of(PC)
    Bn = bh.reindex(C.index).fillna(False).astype(bool)

    hi52 = Hi.rolling(250, min_periods=120).max()
    lo52 = L.rolling(250, min_periods=120).min()

    def bcount(U):

        f = lambda m: (m & U).sum(axis=1).astype(int)

        cnt = {
            "n": U.sum(axis=1).astype(int),
            "a20": f(C > e[20]),
            "a50": f(C > e[50]),
            "a200": f((C > e[200]) & ~young),
            "adv": f(d > 0),
            "dec": f(d < 0),
            "nh": f(Hi >= hi52),
            "nl": f(L <= lo52),
            "rsi60": f(rsi > 60),
            "brk": f(brk > 0),
            "tight": f(Tn),
            "patti": f(Pn),
            "base": f(Bn)
        }

        p = cnt["a20"] / cnt["n"].replace(0, np.nan) * 100

        g = (
            (p >= VD["green"])
            & (p > p.shift(VD["days"]))
            & (cnt["nh"] > cnt["nl"])
        )

        rd = (
            (
                (p < VD["red"])
                & (p < p.shift(VD["days"]))
            )
            | (cnt["nl"] > cnt["nh"])
        )

        cnt["v"] = pd.Series(
            np.where(g, "G", np.where(rd, "R", "Y")),
            index=C.index
        )

        return {
            k: x.iloc[-120:].tolist()
            for k, x in cnt.items()
        }

    ret = (
        C.pct_change()
        .clip(-.25, .25)
        .where(LQ.shift(1, fill_value=False))
    )

    ew = (
        (1 + ret.mean(axis=1).fillna(0))
        .iloc[-250:]
        .cumprod() * 100
    )

    breadth = {
        "dates": C.index[-120:].tolist(),
        "all": bcount(C.notna()),
        "liq": bcount(LQ),
        "ew": ew.round(2).tolist(),
        "ewd": ew.index.tolist()
    }

    # Generate stock charts.

    os.makedirs(f"{OUT}/charts", exist_ok=True)

    idx = C.index[-260:].tolist()

    for sym in df["sym"]:

        cols = [
            x[sym].iloc[-260:].round(2).tolist()
            for x in (O, Hi, L, C)
        ] + [
            V[sym].iloc[-260:].tolist()
        ]

        rows = [
            [a, *q]
            for a, q in zip(idx, zip(*cols))
            if q[3] == q[3]
        ]

        m = {
            k: v.index[v[sym].to_numpy()].tolist()
            for k, v in mk.items()
        }

        with open(
            f"{OUT}/charts/{re.sub(r'[^A-Za-z0-9_-]', '_', sym)}.json",
            "w"
        ) as f:

            json.dump(
                {"r": rows, "m": m},
                f,
                separators=(",", ":")
            )

    out = {
        "date": C.index[-1],
        "mcap": os.path.exists(MCAP),
        "health": health,
        "breadth": breadth,
        "excluded": excl,
        "built": dt.datetime.now(
            dt.timezone.utc
        ).isoformat(timespec="minutes"),
        "stocks": json.loads(df.to_json(orient="records"))
    }

    with open(f"{OUT}/data.json", "w") as f:
        json.dump(out, f, separators=(",", ":"))

    print(
        C.index[-1],
        len(df),
        "stocks | tight",
        int(tight.sum()),
        "| patti",
        int(patti.sum())
    )


if __name__ == "__main__":
    run(
        pd.read_csv(HIST)
        if "--no-fetch" in sys.argv
        else update()
    )
