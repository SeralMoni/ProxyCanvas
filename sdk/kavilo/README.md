# Kavilo SDK

Python SDK for `https://www.kavilocreativeai.app`.

Kavilo uses Clerk for authentication and Convex for functions and storage. The
SDK saves the long-lived Clerk `__client` cookie plus its `session_id`, refreshes
the short-lived Convex JWT automatically, and calls Convex's HTTP API.

## Configuration

Copy `config/kavilo_accounts.example.json` to
`config/kavilo_accounts.json`. The real file is ignored by Git.

```python
from sdk.kavilo import KaviloClient

client = KaviloClient.from_config(
    "config/kavilo_accounts.json",
    label="default",
)
```

The account record stores:

```text
client_token   Clerk __client cookie
session_id     Clerk sess_... identifier
project_id     Existing Kavilo project
```

Short-lived `__session` JWTs are not persisted.

When `project_id` is missing, the SDK attempts to discover it from the current
account's recent generation records.

## Import A DevTools Capture

```python
client = KaviloClient.from_curl_capture(
    "capture.txt",
    project_id="kh7...",
    config_path="config/kavilo_accounts.json",
    account_label="default",
)
client.refresh_session_token()
client.discover_project_id()
client.persist_credentials()
```

The capture contains live credentials. Keep it private and revoke the browser
session after sharing or exposing it.

## Generate Images

```python
batch = client.generate_images(
    "A cinematic perfume campaign.",
    reference_paths=["reference-1.png", "reference-2.png"],
    aspect_ratio="3:4",
    quality="medium",
    resolution="4k",
    output_format="png",
    num=3,
)

paths = client.download_results(batch, "output")
```

Confirmed qualities:

```text
medium
high
```

Confirmed resolutions:

```text
2k
4k
```

Kavilo currently appears to reuse an upstream result when `count > 1`.
`generate_images()` therefore submits independent `count: 1` Actions by
default. Pass `independent_requests=False` only when the native batch behavior
is specifically desired.

## Status And Refunds

Terminal statuses are `ready` and `failed`.

```python
print(batch.status)
print(batch.refunded_count)

for generation in batch.generations:
    print(
        generation.generation_id,
        generation.status,
        generation.output_url,
        generation.error_message,
        generation.was_refunded,
    )
```

The SDK polls:

```text
projects:listRecentGenerationItemsPage
```

and matches the IDs returned by:

```text
projects:createImageGenerationFromParams
```
