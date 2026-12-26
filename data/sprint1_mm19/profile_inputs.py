import pandas as pd, pyarrow.parquet as pq

CSV = "/mnt/user-data/uploads/Western AI - MarketMove/sample_for_MM-19_v2.csv"
PQ  = "/mnt/user-data/uploads/Western AI - MarketMove/trades_for_MM-19.parquet"

print("="*70); print("TOKEN FILE"); print("="*70)
head = pd.read_csv(CSV, nrows=3)
print("columns:", list(head.columns))
idcols = [c for c in head.columns if "token" in c or "id" in c.lower()]
df = pd.read_csv(CSV, dtype={c: str for c in idcols})
print("rows:", len(df), "| unique token_id:", df.token_id.nunique())
print()
print(df.head(3).to_string())
print()
for c in df.columns:
    if df[c].dtype == bool or df[c].nunique() <= 8:
        print(f"-- {c}"); print(df[c].value_counts(dropna=False).to_string()); print()
print("condition_id present:", df.condition_id.notna().sum() if "condition_id" in df else "n/a")
print("null counts:\n", df.isna().sum().to_string())

print(); print("="*70); print("TRADES FILE"); print("="*70)
f = pq.ParquetFile(PQ)
print("rows:", f.metadata.num_rows, "| row groups:", f.metadata.num_row_groups)
print("schema:"); print(f.schema_arrow)
