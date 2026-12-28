"""Download and verify all 735 RCAEval cases from Hugging Face."""

import argparse

import pandas as pd
from huggingface_hub import snapshot_download

from sre_flow import DATA


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--re2-ob", action="store_true", help="Only the 90 Online Boutique RE2 cases")
    parser.add_argument("--verify-only", action="store_true", help="Check local files without downloading")
    args = parser.parse_args()
    if not args.verify_only:
        download(args.re2_ob)
    verify(args.re2_ob)


def download(re2_ob):
    DATA.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        repo_id="phamquiluan/RCAEval",
        repo_type="dataset",
        allow_patterns=["cases.parquet", "re2ob_*"] if re2_ob else ["cases.parquet", "re1*", "re2*", "re3*"],
        local_dir=str(DATA),
        max_workers=4,
    )


def verify(re2_ob):
    catalog = pd.read_parquet(DATA / "cases.parquet")
    if re2_ob:
        catalog = catalog[catalog.dataset == "RE2-OB"]
    expected_count = 90 if re2_ob else 735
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
    if len(catalog) != expected_count or catalog.case.nunique() != expected_count or missing:
        raise RuntimeError(f"Expected {expected_count} distinct cases; got {len(catalog)}. Missing files: {missing[:20]}")
    print(f"Verified all {len(catalog)} cases under {DATA}")


if __name__ == "__main__":
    main()
