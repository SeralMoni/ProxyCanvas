# Weavy SDK

Python SDK for the private workflow API used by `https://app.weavy.ai/`.

Requires Python 3.10+ and `requests`. IndexedDB import additionally requires
Playwright and an installed Chromium-compatible browser.

## Authentication

Weavy uses Firebase ID tokens. Save the long-lived Firebase refresh token; the SDK refreshes the short-lived ID token automatically and writes rotated credentials back to the selected config account.

Copy `config/weavy_config.example.json` to `config/weavy_config.json`, then:

```python
from sdk.weavy import WeavyClient

client = WeavyClient.from_config("config/weavy_config.json", label="default")
```

Environment variables are also supported:

```text
WEAVY_REFRESH_TOKEN
WEAVY_ID_TOKEN
WEAVY_EXPIRES_AT
WEAVY_FIREBASE_API_KEY
WEAVY_UID
WEAVY_EMAIL
```

## Import From IndexedDB

The logged-in Firebase record lives in:

```text
firebaseLocalStorageDb / firebaseLocalStorage
```

Read it from a dedicated Playwright browser profile:

```python
client = WeavyClient.from_indexeddb(
    user_data_dir="runtime/weavy-browser-profile",
    config_path="config/weavy_config.json",
    account_label="default",
)
client.persist_credentials()
```

The profile must already be logged into Weavy. A normal Chrome or Edge profile may be locked while the browser is running, so a dedicated automation profile is recommended.

## Low-Level API

```python
recipe = client.create_recipe()
asset = client.upload_asset("reference.png", recipe_id=recipe.recipe_id)

nodes, edges, model_node = client.build_image_edit_graph(
    prompt="Create a cinematic portrait.",
    assets=[asset],
    model="GPT Image 2",
    quality="high",
    size="3840x2160",
)

client.save_recipe(recipe.recipe_id, nodes=nodes, edges=edges)
batch = client.execute_recipe(
    recipe.recipe_id,
    nodes=[model_node],
    number_of_runs=1,
)
batch = client.wait_for_batch(recipe.recipe_id, batch.batch_id)
print(batch.credits)

for image in batch.results():
    print(image["url"], image.get("width"), image.get("height"))

if batch.results():
    client.set_recipe_poster(recipe.recipe_id, batch.results()[0]["url"])
```

## High-Level Image Edit

```python
batch = client.generate_image_edit(
    "Create a cinematic portrait.",
    ["reference-1.png", "reference-2.png"],
    model="GPT Image 2",
    quality="high",
    size="3840x2160",
    number_of_runs=1,
)
```

When multiple reference images are provided, the SDK follows the captured Weavy
graph shape: the edit node receives `image`, `image_1`, `image_2`, ... in one
`execute` request. Batch status responses expose those references as
`node_run.input_images`.

## High-Level Text To Image

GPT Image 2 without a reference image uses Weavy's separate `gpt_image_1`
generation node:

```python
batch = client.generate_image(
    "A cinematic city at sunrise.",
    model="GPT Image 2",
    quality="low",
    size="2048x2048",
    background="opaque",
    number_of_runs=5,
)
print(batch.credits)
```

Credits are parsed from Weavy batch responses: `remainingCredits` and
`userRemainingCredits`. The `/api/v1/users` endpoint exists, but its response has
not been confirmed as a reliable credits source.

The CLI example can import a current Bearer token from a DevTools cURL capture
and download completed images:

```text
python sdk/weavy/examples/weavy_text_to_image.py \
  --curl-file capture.txt \
  --prompt-file prompt.txt \
  --output-dir output \
  --quality low \
  --size 2048x2048 \
  --num 3
```

Both GPT Image 2 generation modes support:

```text
auto
1024x1024
1536x1024
1024x1536
2048x2048
2048x1152
3840x2160
2160x3840
```

Batch status is normalized to:

```text
PENDING
RUNNING
COMPLETED
FAILED
PARTIALLY_COMPLETED
```

Failed node runs expose `error` and `refunded_at`. `batch.refunded_run_count` counts runs with a confirmed refund.
