from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.kavilo import KaviloClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate images with Kavilo")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "kavilo_accounts.json")
    parser.add_argument("--account", default=None)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--reference", type=Path, action="append", default=[])
    parser.add_argument("--ratio", default="1:1")
    parser.add_argument("--quality", choices=["medium", "high"], default="medium")
    parser.add_argument("--resolution", choices=["2k", "4k"], default="2k")
    parser.add_argument("--num", type=int, default=1)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()

    client = KaviloClient.from_config(args.config, label=args.account)
    batch = client.generate_images(
        args.prompt,
        reference_paths=args.reference,
        aspect_ratio=args.ratio,
        quality=args.quality,
        resolution=args.resolution,
        num=args.num,
    )
    print(f"status={batch.status}")
    print(f"refunded={batch.refunded_count}")
    for path in client.download_results(batch, args.output_dir):
        print(f"saved={path}")


if __name__ == "__main__":
    main()
