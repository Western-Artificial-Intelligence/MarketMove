import pandas as pd, numpy as np
pd.set_option("display.width", 200)
out = pd.read_parquet("recon_all.parquet")
N = len(out)

print("="*78); print("FUNNEL: how 9,485 tokens shrink to a usable label"); print("="*78)
steps = []
def step(label, mask):
    steps.append((label, int(mask.sum()), mask.sum()/N))
    return mask

m = pd.Series(True, index=out.index);              step("all tokens in sample", m)
m = m & out.n_all.gt(0);                           step("has >=1 real (non-exchange) trade", m)
m = m & out.p_t_last.notna();                      step("has a price at or before T", m)
m = m & out.p_6h_last.notna();                     step("has a price at or before T+6h", m)
m = m & ~out.resolves_within_6h;                   step("market does not resolve inside the horizon", m)
m = m & out.n_post.ge(1);                          step("has >=1 real trade strictly inside (T, T+6h]", m)
for lbl, n, p in steps: print(f"{lbl:<52} {n:6,}  {p:6.1%}")

print(); print("="*78); print("STALENESS: tightening the gap to the T+6h mark"); print("="*78)
base = out[out.p_6h_last.notna() & ~out.resolves_within_6h]
print(f"{'max gap allowed':<22}{'tokens':>9}{'% of 9,485':>12}{'both sides of mkt':>20}")
for secs, lbl in [(300,"5 min"),(900,"15 min"),(1800,"30 min"),(3600,"1 hour"),
                  (7200,"2 hours"),(21600,"6 hours"),(10**9,"no limit")]:
    k = base[base.gap_last <= secs]
    pairs = k.groupby("market_id").token_id.nunique().ge(2).sum()
    print(f"{lbl:<22}{len(k):>9,}{len(k)/N:>11.1%}{pairs:>20,}")

print(); print("="*78); print("STRATEGY COMPARISON (tokens where both are defined)"); print("="*78)
c = out[out.p_6h_last.notna() & out.p_6h_vwap.notna()]
d = (c.p_6h_last - c.p_6h_vwap).abs()
print(f"tokens where last-trade and VWAP(+/-15m) both defined: {len(c):,}")
print(f"median |difference|: {d.median():.4f}   mean: {d.mean():.4f}   95th pct: {d.quantile(.95):.4f}")
print(f"disagree by >0.01: {(d>0.01).sum():,} ({(d>0.01).mean():.1%})   by >0.05: {(d>0.05).sum():,} ({(d>0.05).mean():.1%})")
n = out[out.p_6h_last.notna() & out.p_6h_nearest.notna()]
dn = (n.p_6h_last - n.p_6h_nearest).abs()
print(f"\nlast-trade vs nearest-trade: median |diff| {dn.median():.4f}, differ at all: {(dn>0).mean():.1%}")

print(); print("="*78); print("LABEL DISTRIBUTION (30-min staleness cap)"); print("="*78)
u = base[(base.gap_last <= 1800) & base.p_t_last.notna()].copy()
u["delta_p"] = u.p_6h_last - u.p_t_last
print(f"usable tokens: {len(u):,}")
print(u.delta_p.describe(percentiles=[.05,.25,.5,.75,.95]).to_string())
print(f"\nexactly zero move: {(u.delta_p==0).mean():.1%}")
for band in [0.01, 0.02, 0.05]:
    up=(u.delta_p>band).mean(); dn_=(u.delta_p<-band).mean(); fl=1-up-dn_
    print(f"dead band +/-{band:<5}  UP {up:6.1%}  FLAT {fl:6.1%}  DOWN {dn_:6.1%}")
u.to_parquet("usable_30min.parquet", index=False)
