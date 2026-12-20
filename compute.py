"""BTC AI Navigator compute — pure stdlib indicators from stored closed UTC bars.

Every function returns a plain float / dict or None when history is insufficient.
Zero opinion labels or directional predictions.
"""
import math


def sma(vals, n):
    if len(vals) < n:
        return None
    return sum(vals[-n:]) / n


def ema(vals, n):
    if len(vals) < n:
        return None
    k = 2.0 / (n + 1.0)
    e = sum(vals[:n]) / n
    for v in vals[n:]:
        e = v * k + e * (1.0 - k)
    return e


def _wilder_rma(vals, n):
    val = sum(vals[:n]) / n
    for v in vals[n:]:
        val = (val * (n - 1) + v) / n
    return val


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains, losses = [], []
    for a, b in zip(closes, closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    ag = _wilder_rma(gains, n)
    al = _wilder_rma(losses, n)
    if al == 0:
        return 100.0 if ag > 0 else 50.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def true_ranges(bars):
    out = []
    for i in range(1, len(bars)):
        h, l = bars[i][2], bars[i][3]
        pc = bars[i - 1][4]
        out.append(max(h - l, abs(h - pc), abs(l - pc)))
    return out


def atr(bars, n=14):
    tr = true_ranges(bars)
    if len(tr) < n:
        return None
    return _wilder_rma(tr, n)


def adx(bars, n=14):
    if len(bars) < 2 * n + 1:
        return None
    trs, pdm, ndm = [], [], []
    for i in range(1, len(bars)):
        h, l = bars[i][2], bars[i][3]
        ph, pl, pc = bars[i - 1][2], bars[i - 1][3], bars[i - 1][4]
        up, dn = h - ph, pl - l
        pdm.append(up if (up > dn and up > 0) else 0.0)
        ndm.append(dn if (dn > up and dn > 0) else 0.0)
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))

    def wilder(xs):
        acc = sum(xs[:n])
        out = [acc]
        for x in xs[n:]:
            acc = acc - acc / n + x
            out.append(acc)
        return out

    tr_s, p_s, n_s = wilder(trs), wilder(pdm), wilder(ndm)
    dxs = []
    for tr, p, nn in zip(tr_s, p_s, n_s):
        if tr == 0:
            dxs.append(0.0)
            continue
        pdi, ndi = 100.0 * p / tr, 100.0 * nn / tr
        if pdi + ndi == 0:
            dxs.append(0.0)
            continue
        dxs.append(100.0 * abs(pdi - ndi) / (pdi + ndi))
    if len(dxs) < n:
        return None
    return _wilder_rma(dxs, n)


def realized_vol(closes, n=30):
    """Annualised stdev of daily log returns, in percent."""
    if len(closes) < n + 1:
        return None
    rets = []
    for a, b in zip(closes[-n - 1:], closes[-n:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return (var ** 0.5) * (365.0 ** 0.5) * 100.0


def realized_vol_percentile(closes, n=30, lookback=365):
    """Latest n-day RV and its percentile over up to `lookback` rolling daily windows."""
    if len(closes) < n + 31:
        return realized_vol(closes, n), None
    start = max(n + 1, len(closes) - lookback)
    rvs = []
    for end in range(start, len(closes) + 1):
        rv = realized_vol(closes[:end], n)
        if rv is not None:
            rvs.append(rv)
    if len(rvs) < 30:
        return (rvs[-1] if rvs else None), None
    cur = rvs[-1]
    pct = 100.0 * sum(1 for x in rvs if x <= cur) / len(rvs)
    return cur, pct


def pct_change(series, periods=30):
    if len(series) < periods + 1:
        return None
    old, new = series[-periods - 1][1], series[-1][1]
    if not old:
        return None
    return (new / old - 1.0) * 100.0


def percentile_of(series, value, min_points=30):
    vals = [v for _, v in series if v is not None]
    if len(vals) < min_points or value is None:
        return None
    below = sum(1 for v in vals if v <= value)
    return 100.0 * below / len(vals)


def correlation(xs, ys, min_points=20):
    n = min(len(xs), len(ys))
    if n < min_points:
        return None
    xs, ys = xs[-n:], ys[-n:]
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    vx = sum((a - mx) ** 2 for a in xs) ** 0.5
    vy = sum((b - my) ** 2 for b in ys) ** 0.5
    if vx == 0 or vy == 0:
        return None
    return cov / (vx * vy)


def rolling_vwap(bars, n):
    """Exact VWAP over last n closed bars. Uses quote_vol if available, else typical price * vol."""
    if len(bars) < n:
        return None
    window = bars[-n:]
    tot_v = sum(b[5] for b in window)
    if tot_v <= 0:
        return None
    tot_qv = sum(b[6] for b in window if len(b) >= 7)
    if tot_qv > 0:
        return tot_qv / tot_v
    tot_tpv = sum(((b[2] + b[3] + b[4]) / 3.0) * b[5] for b in window)
    return tot_tpv / tot_v


def anchored_vwap(bars, anchor_ts):
    """Exact VWAP anchored from anchor_ts (inclusive) through the latest closed bar."""
    window = [b for b in bars if b[0] >= anchor_ts]
    if len(window) < 2:
        return None
    tot_v = sum(b[5] for b in window)
    if tot_v <= 0:
        return None
    tot_qv = sum(b[6] for b in window if len(b) >= 7)
    if tot_qv > 0:
        return tot_qv / tot_v
    tot_tpv = sum(((b[2] + b[3] + b[4]) / 3.0) * b[5] for b in window)
    return tot_tpv / tot_v


def volume_profile(bars, bin_size=100.0, va_pct=0.70):
    """Compute POC, VAH, VAL (70% value area), and interior HVN/LVN zones from closed bars."""
    if len(bars) < 24:
        return None
    bins = {}
    for b in bars:
        hi, lo, vol = b[2], b[3], b[5]
        if vol <= 0 or hi < lo:
            continue
        b_lo = int(math.floor(lo / bin_size))
        b_hi = int(math.floor(hi / bin_size))
        n_bins = b_hi - b_lo + 1
        per_bin = vol / n_bins
        for idx in range(b_lo, b_hi + 1):
            bins[idx] = bins.get(idx, 0.0) + per_bin
    if not bins:
        return None
    total_vol = sum(bins.values())
    if total_vol <= 0:
        return None
    poc_idx = max(bins, key=lambda k: bins[k])
    sorted_keys = sorted(bins.keys())
    pos = sorted_keys.index(poc_idx)
    lo_i = pos
    hi_i = pos
    acc = bins[poc_idx]
    target = total_vol * va_pct
    while acc < target and (lo_i > 0 or hi_i < len(sorted_keys) - 1):
        up_v = bins[sorted_keys[hi_i + 1]] if hi_i + 1 < len(sorted_keys) else -1.0
        dn_v = bins[sorted_keys[lo_i - 1]] if lo_i - 1 >= 0 else -1.0
        if up_v >= dn_v and hi_i + 1 < len(sorted_keys):
            hi_i += 1
            acc += up_v
        elif lo_i - 1 >= 0:
            lo_i -= 1
            acc += dn_v
        else:
            break

    # Identify true macro local-peak HVNs and local-valley LVNs (plateau-aware, 7-bin triangular smooth)
    min_sep = max(8, int(round(1000.0 / bin_size)))
    val_key = sorted_keys[lo_i]
    vah_key = sorted_keys[hi_i]
    min_k, max_k = sorted_keys[0], sorted_keys[-1]
    dense = [bins.get(k, 0.0) for k in range(min_k, max_k + 1)]
    n_d = len(dense)
    weights = (1.0, 2.0, 3.0, 4.0, 3.0, 2.0, 1.0)
    smooth = []
    for i in range(n_d):
        acc_w, acc_v = 0.0, 0.0
        for offset, w in enumerate(weights, -3):
            j = min(max(i + offset, 0), n_d - 1)
            acc_v += dense[j] * w
            acc_w += w
        smooth.append(acc_v / acc_w)

    # Collapse contiguous equal values into plateaus (start_i, end_i, val) so flat tops/bottoms are caught
    runs = []
    s_i = 0
    for i in range(1, n_d + 1):
        if i == n_d or abs(smooth[i] - smooth[s_i]) > 1e-12:
            runs.append((s_i, i - 1, smooth[s_i]))
            s_i = i

    peak_keys = []
    valley_keys = []
    for r_idx in range(1, len(runs) - 1):
        st_i, en_i, val = runs[r_idx]
        left_v = runs[r_idx - 1][2]
        right_v = runs[r_idx + 1][2]
        mid_k = min_k + (st_i + en_i) // 2
        if val > left_v and val > right_v:
            peak_keys.append((mid_k, val))
        elif val < left_v and val < right_v and val_key < mid_k < vah_key:
            valley_keys.append((mid_k, val))

    hvns = []
    for k, _ in sorted(peak_keys, key=lambda x: -x[1]):
        if abs(k - poc_idx) < min_sep:
            continue
        if any(abs(k - h) < min_sep for h in hvns):
            continue
        hvns.append(k)
        if len(hvns) >= 2:
            break

    lvns = []
    for k, _ in sorted(valley_keys, key=lambda x: x[1]):
        if abs(k - poc_idx) < min_sep:
            continue
        if any(abs(k - l) < min_sep for l in lvns):
            continue
        lvns.append(k)
        if len(lvns) >= 2:
            break

    return {
        "poc": (poc_idx + 0.5) * bin_size,
        "vah": (vah_key + 1.0) * bin_size,
        "val": val_key * bin_size,
        "hvns": sorted((k + 0.5) * bin_size for k in hvns),
        "lvns": sorted((k + 0.5) * bin_size for k in lvns),
        "bins": [{"p": round((k + 0.5) * bin_size, 2), "v": round(bins[k], 2)} for k in sorted_keys],
        "bin_size": bin_size,
        "bars": len(bars),
    }


def swing_pivots(bars, left=2, right=2):
    """Pure geometric fractal swing highs and lows from closed bars.
    Returns (recent_highs, recent_lows) as [(ts, price)] oldest->newest.
    """
    highs, lows = [], []
    if len(bars) < left + right + 1:
        return highs, lows
    for i in range(left, len(bars) - right):
        hi = bars[i][2]
        lo = bars[i][3]
        if all(hi >= bars[j][2] for j in range(i - left, i + right + 1) if j != i) and any(
            hi > bars[j][2] for j in range(i - left, i + right + 1) if j != i
        ):
            highs.append((bars[i][0], hi))
        if all(lo <= bars[j][3] for j in range(i - left, i + right + 1) if j != i) and any(
            lo < bars[j][3] for j in range(i - left, i + right + 1) if j != i
        ):
            lows.append((bars[i][0], lo))
    return highs[-4:], lows[-4:]


def swing_levels_7bar(bars, ref_price, lookback=120, floor_lookback=45, left_right=3):
    """7-bar (L=3/R=3) closed 1D fractal swing structure: upper_level, lower_level, structural_floor."""
    if not bars or len(bars) < left_right * 2 + 1:
        return None
    window = bars[-lookback:]
    highs, lows = [], []
    n = len(window)
    for i in range(left_right, n - left_right):
        ts = int(window[i][0])
        hi = window[i][2]
        lo = window[i][3]
        if all(hi >= window[i - j][2] and hi > window[i + j][2] for j in range(1, left_right + 1)):
            highs.append((ts, hi))
        if all(lo <= window[i - j][3] and lo < window[i + j][3] for j in range(1, left_right + 1)):
            lows.append((ts, lo))

    above_highs = [p for p in highs if p[1] > ref_price]
    upper = above_highs[-1] if above_highs else (highs[-1] if highs else None)

    floor_cutoff_ts = int(window[-min(floor_lookback, n)][0])
    recent_lows = [p for p in lows if p[0] >= floor_cutoff_ts] or lows
    floor = min(recent_lows, key=lambda p: p[1]) if recent_lows else None

    below_lows = [
        p for p in lows
        if p[1] < ref_price and (floor is None or p[1] > floor[1])
    ]
    lower = below_lows[-1] if below_lows else None

    return {
        "upper_level": upper,
        "lower_level": lower,
        "structural_floor": floor,
        "swing_highs": highs[-6:],
        "swing_lows": lows[-6:],
    }


def spot_cvd(bars, n):
    """Net spot taker delta (BTC) over last n closed bars when taker_buy_vol is present."""
    if len(bars) < n:
        return None
    window = bars[-n:]
    if not all(len(b) >= 8 and b[7] > 0 for b in window):
        return None
    # delta = buy - sell = buy - (total - buy) = 2*buy - total
    return sum(2.0 * b[7] - b[5] for b in window)


def bs_25d_strikes(spot, atm_iv_pct, dte):
    """Return (~25-delta put_strike, ~25-delta call_strike) using stdlib Black-Scholes log-normal delta."""
    if spot is None or atm_iv_pct is None or dte is None or spot <= 0 or atm_iv_pct <= 0 or dte <= 0:
        return None, None
    z = 0.67448975  # N^{-1}(0.75)
    t_yr = float(dte) / 365.0
    sigma = float(atm_iv_pct) / 100.0
    sig_sqrt_t = sigma * math.sqrt(t_yr)
    drift = 0.5 * sigma * sigma * t_yr
    put_k = float(spot) * math.exp(-z * sig_sqrt_t + drift)
    call_k = float(spot) * math.exp(z * sig_sqrt_t + drift)
    return put_k, call_k
