"""MM-19: six-hour label reconstruction.

Compares price-reconstruction strategies at T and T+6h, with explicit
rejection reasons instead of forcing a price when evidence is inadequate.
"""
import pandas as pd, numpy as np, pyarrow.parquet as pq

CSV = "/mnt/user-data/uploads/Western AI - MarketMove/sample_for_MM-19_v2.csv"
PQ  = "/mnt/user-data/uploads/Western AI - MarketMove/trades_for_MM-19.parquet"
H   = 21600          # six hours in seconds
VWAP_HALFWIN = 900   # +/- 15 min

idcols = ["market_id","event_id","token_id","pair_token_id","condition_id"]
tok = pd.read_csv(CSV, dtype={c: str for c in idcols})

tr = pq.read_table(PQ).to_pandas()
tr = tr[~tr.exchange_row].copy()          # drop exchange-side mirror rows
tr = tr.sort_values(["token_id","secs_from_T"])

def last_at_or_before(g, mark):
    """Last real trade at or before `mark`. Returns (price, secs_offset)."""
    s = g[g.secs_from_T <= mark]
    if s.empty: return (np.nan, np.nan)
    r = s.iloc[-1]
    return (r.price, mark - r.secs_from_T)

def nearest(g, mark):
    s = g
    if s.empty: return (np.nan, np.nan)
    i = (s.secs_from_T - mark).abs().idxmin()
    r = s.loc[i]
    return (r.price, abs(mark - r.secs_from_T))

def vwap(g, mark, half):
    s = g[(g.secs_from_T >= mark-half) & (g.secs_from_T <= mark+half)]
    if s.empty or s.size_shares.sum() <= 0: return (np.nan, np.nan, 0, 0.0)
    p = float((s.price * s.size_shares).sum() / s.size_shares.sum())
    return (p, 0.0, len(s), float(s.size_shares.sum()))

rows = []
for tid, g in tr.groupby("token_id", sort=False):
    pre  = g[g.secs_from_T <= 0]
    post = g[(g.secs_from_T > 0) & (g.secs_from_T <= H)]

    p_t_last,  t_gap_last  = last_at_or_before(g, 0)
    p_t_vwap,  _, t_vw_n, t_vw_vol = vwap(g, 0, VWAP_HALFWIN)

    p_6_last,  gap_last  = last_at_or_before(g, H)
    p_6_near,  gap_near  = nearest(g, H)
    p_6_vwap,  _, vw_n, vw_vol = vwap(g, H, VWAP_HALFWIN)

    rows.append(dict(
        token_id=tid,
        n_pre=len(pre), n_post=len(post), n_all=len(g),
        vol_pre=float(pre.size_shares.sum()), vol_post=float(post.size_shares.sum()),
        p_t_last=p_t_last, t_gap_last=t_gap_last,
        p_t_vwap=p_t_vwap, t_vwap_n=t_vw_n,
        p_6h_last=p_6_last, gap_last=gap_last,
        p_6h_nearest=p_6_near, gap_nearest=gap_near,
        p_6h_vwap=p_6_vwap, vwap_n=vw_n, vwap_vol=vw_vol,
    ))

rec = pd.DataFrame(rows)
out = tok.merge(rec, on="token_id", how="left")
for c in ["n_pre","n_post","n_all","vwap_n","t_vwap_n"]:
    out[c] = out[c].fillna(0).astype(int)

out.to_parquet("recon_all.parquet", index=False)
print("tokens in sample:", len(tok))
print("tokens with any real trade:", out.n_all.gt(0).sum())
print("have p_t (last<=T):", out.p_t_last.notna().sum())
print("have p_6h (last<=T+6h):", out.p_6h_last.notna().sum())
print("have p_6h (vwap +/-15m):", out.p_6h_vwap.notna().sum())
print("\ngap_last (secs between trade used and the T+6h mark):")
print(out.gap_last.describe(percentiles=[.25,.5,.75,.9,.95]).to_string())
