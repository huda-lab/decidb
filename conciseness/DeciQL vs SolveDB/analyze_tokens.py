import os
import pandas as pd
from scipy import stats


def count_words(text: str) -> int:
    # A token made only of brackets or separators, such as a lone "(" left
    # by a line break, is layout rather than a word, so it is not counted.
    return sum(1 for tok in text.split() if tok.strip("()[]{};,"))


def ci95_lo(x):
    lo, _ = stats.t.interval(0.95, df=len(x) - 1, loc=x.mean(), scale=stats.sem(x))
    return lo


def ci95_hi(x):
    _, hi = stats.t.interval(0.95, df=len(x) - 1, loc=x.mean(), scale=stats.sem(x))
    return hi


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXAMPLES = range(1, 10)  # Example1..Example9
N = len(EXAMPLES)

rows = []
for i in EXAMPLES:
    folder = os.path.join(BASE_DIR, f"Example{i}")
    for lang in ("solvedb", "deciql"):
        path = os.path.join(folder, lang)
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        rows.append({
            "example": i,
            "language": lang,
            "characters": len(text),
            "words": count_words(text),
            # non-blank lines only, so blank separator lines don't inflate the count
            "lines": sum(1 for line in text.splitlines() if line.strip()),
        })

df = pd.DataFrame(rows)

pivot = df.pivot(index="example", columns="language", values=["characters", "words", "lines"])

metrics = ["characters", "words", "lines"]
table = pd.DataFrame(index=list(EXAMPLES))
table.index.name = "example"

for m in metrics:
    table[f"{m}_solvedb"]   = pivot[m]["solvedb"].values
    table[f"{m}_deciql"] = pivot[m]["deciql"].values
    table[f"{m}_ratio"]  = (pivot[m]["deciql"] / pivot[m]["solvedb"]).values

print("\n=== Per-example counts and DeciQL/SolveDB ratios ===")
print(table.to_string(float_format="{:.3f}".format))

print(f"\n=== Summary (mean and 95% CI of ratio across {N} examples) ===")
for m in metrics:
    ratios = table[f"{m}_ratio"]
    mean = ratios.mean()
    lo, hi = stats.t.interval(0.95, df=len(ratios) - 1, loc=mean, scale=stats.sem(ratios))
    print(f"  {m}: mean ratio = {mean:.3f}  95% CI [{lo:.3f}, {hi:.3f}]  "
          f"(DeciQL {(1 - mean) * 100:.1f}% shorter; shorter in {(ratios < 1).sum()}/{N})")