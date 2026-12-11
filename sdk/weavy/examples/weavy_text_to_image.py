from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.weavy import WeavyClient


def token_from_curl(path: Path) -> str:
    text = path.read_text(encoding="utf-8-sig")
    match = re.search(r"authorization:\s*Bearer\s+([^'\"\s]+)", text, re.IGNORECASE)
    if not match:
        raise SystemExit(f"No Bearer token found in {path}")
    return match.group(1)


def download_results(results: list[dict], output_dir: Path, batch_id: str) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    for index, result in enumerate(results, start=1):
        url = result.get("url") or result.get("originalUrl")
        if not url:
            continue
        extension = Path(str(url).split("?", 1)[0]).suffix or ".png"
        destination = output_dir / f"weavy_{batch_id}_{index:02d}{extension}"
        response = requests.get(url, timeout=120)
        response.raise_for_status()
        destination.write_bytes(response.content)
        saved.append(destination)
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate images with Weavy GPT Image 2")
    parser.add_argument("--curl-file", type=Path, required=True)
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--quality", choices=["auto", "low", "medium", "high"], default="medium")
    parser.add_argument("--size", default="1024x1024")
    parser.add_argument("--background", choices=["opaque", "transparent"], default="opaque")
    parser.add_argument("--num", type=int, default=1)
    args = parser.parse_args()

    client = WeavyClient(id_token=token_from_curl(args.curl_file))
    batch = client.generate_image(
        args.prompt_file.read_text(encoding="utf-8-sig").strip(),
        quality=args.quality,
        size=args.size,
        background=args.background,
        number_of_runs=args.num,
    )
    saved = download_results(batch.results(), args.output_dir, batch.batch_id)
    print(f"batch_id={batch.batch_id}")
    print(f"recipe_id={batch.recipe_id}")
    print(f"status={batch.status}")
    print(f"results={len(batch.results())}")
    print(f"refunded_runs={batch.refunded_run_count}")
    print(f"remaining_credits={batch.user_remaining_credits or batch.remaining_credits}")
    for error in batch.errors():
        print(f"error={error}")
    for path in saved:
        print(f"saved={path}")


if __name__ == "__main__":
    main()
