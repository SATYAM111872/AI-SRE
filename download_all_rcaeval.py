"""Download and verify all 735 RCAEval cases from Hugging Face."""

from pathlib import Path

import pandas as pd
from huggingface_hub import snapshot_download


DATA = Path(__file__).resolve().parent / "data" / "rcaeval"


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id="phamquiluan/RCAEval",
        repo_type="dataset",
        allow_patterns=["cases.parquet", "re1*", "re2*", "re3*"],
        local_dir=str(DATA),
        max_workers=4,
    )
    catalog = pd.read_parquet(DATA / "cases.parquet")
    missing = []
    for row in catalog.itertuples(index=False):
        case_dir = DATA / row.case
        expected = ["metrics.parquet", "inject_time.txt"]
        if row.has_logs:
            expected.append("logs.parquet")
        if row.has_traces:
            expected.append("traces.parquet")
        for name in expected:
            if not (case_dir / name).is_file():
                missing.append(f"{row.case}/{name}")
    if len(catalog) != 735 or missing:
        raise RuntimeError(f"Expected 735 cases; got {len(catalog)}. Missing files: {missing[:20]}")
    print(f"Verified all {len(catalog)} cases under {DATA}")


if __name__ == "__main__":
    main()
