from __future__ import annotations

import argparse
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sdk.kavilo import KaviloClient


def main() -> None:
    parser = argparse.ArgumentParser(description="Import Kavilo Clerk credentials")
    parser.add_argument("capture", type=Path)
    parser.add_argument("--project-id", default=None)
    parser.add_argument("--account", default="default")
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "config" / "kavilo_accounts.json",
    )
    args = parser.parse_args()

    client = KaviloClient.from_curl_capture(
        args.capture,
        project_id=args.project_id,
        config_path=args.config,
        account_label=args.account,
    )
    client.refresh_session_token()
    if not client.project_id:
        try:
            client.discover_project_id(persist=False)
        except Exception as exc:
            print(f"project_id_warning={exc}")
    client.persist_credentials()
    print(f"saved_account={args.account}")
    print(f"user_id={client.credentials.user_id or ''}")
    print(f"session_id={client.credentials.session_id}")
    print(f"project_id={client.project_id or ''}")


if __name__ == "__main__":
    main()
