from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.weavy import WeavyClient


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit(
            "Usage: python weavy_image_edit.py <image_path> [<image_path> ...] <prompt>"
        )
    client = WeavyClient.from_config(ROOT / "config" / "weavy_config.json")
    batch = client.generate_image_edit(sys.argv[-1], sys.argv[1:-1])
    for result in batch.results():
        print(result.get("url"))


if __name__ == "__main__":
    main()
