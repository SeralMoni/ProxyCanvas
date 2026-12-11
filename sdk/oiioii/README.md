# OiiOii SDK

Lightweight SDK for `https://www.oiioii.ai` / `https://api.oiioii.ai`.

Implemented from captured browser traffic:

- Supabase session parsing from `sb-spb-auth-token`
- optional Supabase access-token refresh
- points query
- workspace creation
- workspace asset add/update
- image upload via `check_upload_file` + `upload_file`
- GPT Image 2 canvas submit
- task sync polling
- result metadata lookup
- short-token download with `wm=0`

```python
from sdk.oiioii import OiiOiiClient

client = OiiOiiClient.from_local_storage(open("sb-spb-auth-token.json", encoding="utf-8").read())
workspace_id = client.create_workspace(name="未命名项目")

results = client.generate_image(
    workspace_id=workspace_id,
    prompt="角色穿着水手服，骑着自行车冲向学校",
    reference_paths=["ref.webp"],
    aspect_ratio="3:2",
    resolution="2K",
    num=1,
    download_dir="downloads",
)

print(results[0].uri, results[0].download_path)
```

For long-lived use, pass `refresh_token` plus the Supabase anon key:

```python
client = OiiOiiClient.from_config("config/oiioii_accounts.json")
client.get_points()
```
