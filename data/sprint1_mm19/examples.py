import pandas as pd, numpy as np
pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 44)
out = pd.read_parquet("recon_all.parquet")

def reason(r):
    if r.n_all == 0:                       return "no_real_trades"
    if pd.isna(r.p_t_last):                return "no_trade_at_or_before_T"
    if pd.isna(r.p_6h_last):               return "no_trade_at_or_before_T+6h"
    if r.resolves_within_6h:               return "resolves_inside_horizon"
    if r.n_post == 0:                      return "no_trade_inside_horizon"
    if r.gap_last > 1800:                  return "stale_gap_gt_30min"
    return None
out["excluded_reason"] = out.apply(reason, axis=1)
out["usable"] = out.excluded_reason.isna()
out["delta_p"] = np.where(out.usable, out.p_6h_last - out.p_t_last, np.nan)

print("="*78); print("REJECTION REASONS (first failing rule wins)"); print("="*78)
vc = out.excluded_reason.value_counts(dropna=False).rename(index={np.nan:"USABLE"})
for k,v in vc.items(): print(f"{str(k):<32}{v:>7,}{v/len(out):>8.1%}")

cols = ["question","outcome","p_t_last","p_6h_last","delta_p","gap_last","n_pre","n_post","vol_post","yes_no_source"]
u = out[out.usable].copy()
u["absd"] = u.delta_p.abs()

print(); print("="*78); print("TEN WORKED EXAMPLES"); print("="*78)
picks = pd.concat([
    u.nlargest(3, "n_post"),                               # most liquid
    u[u.absd.between(0.02,0.25)].nlargest(3,"vol_post"),   # real movement
    u[u.absd.lt(0.005)].nlargest(2,"n_post"),              # flat
    u.nsmallest(2, "n_post"),                              # marginal but accepted
]).drop_duplicates("token_id").head(10)
print(picks[cols].to_string(index=False))

print(); print("="*78); print("FAILURE CASES, one per reason"); print("="*78)
fc = out[~out.usable].groupby("excluded_reason", group_keys=False)[out.columns.tolist()].apply(lambda g: g.nlargest(2,"n_all"))
print(fc[["question","outcome","excluded_reason","p_t_last","p_6h_last","gap_last","n_pre","n_post"]].to_string(index=False))

print(); print("="*78); print("STRATEGY DISAGREEMENT ON USABLE ROWS"); print("="*78)
v = u[u.p_6h_vwap.notna()]
dv = (v.p_6h_last - v.p_6h_vwap).abs()
print(f"usable rows where VWAP(+/-15m) also defined: {len(v):,} of {len(u):,}")
print(f"median |last - vwap|: {dv.median():.4f}   >0.01: {(dv>0.01).mean():.1%}   >0.05: {(dv>0.05).mean():.1%}")

print(); print("yes_no_source among usable rows:")
print(u.yes_no_source.value_counts().to_string())

keep = ["market_id","event_id","question","outcome","token_id","pair_token_id","condition_id",
        "T_utc","yes_no_source","resolves_within_6h","p_t_last","t_gap_last","p_6h_last","gap_last",
        "p_6h_nearest","gap_nearest","p_6h_vwap","vwap_n","vwap_vol","delta_p",
        "n_pre","n_post","vol_pre","vol_post","usable","excluded_reason"]
out[keep].to_csv("MM-19_label_reconstruction.csv", index=False)
picks[keep].to_csv("MM-19_ten_examples.csv", index=False)
print(f"\nwrote MM-19_label_reconstruction.csv ({len(out):,} rows) and MM-19_ten_examples.csv")
