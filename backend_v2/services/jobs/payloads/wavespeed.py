from __future__ import annotations

from typing import Any

from .common import apply_payload_mapping, constraints, default, image_count


def translate(source: dict[str, Any], *, model: str, model_config: dict[str, Any]) -> dict[str, Any]:
    if not model_config:
        raise ValueError(f"WaveSpeed 未配置模型：{model}")
    prompt = str(source.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("提示词不能为空")
    limits = constraints(model_config)
    fixed_count = limits.get("fixedImageCount")
    requested_count = next((source[k] for k in ("imageCount", "n", "number") if source.get(k) is not None),
                           default(model_config, "imageCount") or image_count(source, model_config))
    if fixed_count and (isinstance(requested_count, bool) or str(requested_count) not in {str(fixed_count), f"{fixed_count}.0"}):
        raise ValueError(f"此 WaveSpeed 模型每个任务生成 {fixed_count} 张图片")
    refs = source.get("image_urls") or []
    if not isinstance(refs, list):
        raise ValueError("参考图必须是列表")
    maximum = int(limits.get("maxReferenceImages") or 0)
    if maximum and len(refs) > maximum:
        raise ValueError(f"此模型最多支持 {maximum} 张参考图")
    features = model_config.get("features") or {}
    if refs and not features.get("referenceImage", True):
        raise ValueError("此模型不支持参考图")
    mask = str(source.get("mask_data") or "")
    if mask and (not refs or not features.get("mask")):
        raise ValueError("蒙版需要参考图和支持蒙版的模型")

    values = dict(model_config.get("defaults") or {})
    for control in model_config.get("controls") or []:
        key = control.get("key")
        value = source.get(key, values.get(key))
        if value is None or value == "":
            continue
        options = control.get("options") or []
        if options:
            allowed = [option.get("value") if isinstance(option, dict) else option for option in options]
            match = next((option for option in allowed if str(option).lower() == str(value).lower()), None)
            if match is None:
                raise ValueError(f"{control.get('label') or key} 参数无效：{value}")
            value = match
        if control.get("type") == "boolean" and not isinstance(value, bool):
            raise ValueError(f"{key} 必须是布尔值")
        values[key] = value
    formats = (limits.get("outputFormatByBackground") or {}).get(values.get("background"))
    if formats and values.get("outputFormat") not in formats:
        raise ValueError("透明背景需要 PNG 输出格式")

    translated: dict[str, Any] = {"prompt": prompt}
    apply_payload_mapping(translated, values, model_config)
    if "resolution" in translated:
        translated["resolution"] = str(translated["resolution"]).lower()
    translated.update(model=model, image_urls=refs, mask_data=mask, feather=source.get("feather"))
    return translated
