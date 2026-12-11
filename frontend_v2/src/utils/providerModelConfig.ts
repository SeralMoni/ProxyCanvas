import type { RuntimeProvider } from '../services/api';
import type { GenerateParams } from '../types';

type Model = RuntimeProvider['models'][number];
type Control = NonNullable<Model['controls']>[number];
export type ModelExposureKey = string;
type Option = string | number | boolean | { value: string | number | boolean; label?: string };
export type ExposureFieldDraft = {
    enabled: boolean;
    key: string;
    label: string;
    requestField: string;
    type: 'select' | 'boolean' | 'number';
    optionsText: string;
    defaultValue: string;
};
export type ModelDraft = {
    label: string;
    controls: Record<string, ExposureFieldDraft>;
    original?: Model;
    advancedJson?: string;
};

const BASE_KEYS = ['ratio', 'resolution', 'quality', 'imageCount'];
export const EXPOSURE_REQUEST_FIELDS: Record<string, string> = { ratio: 'size', resolution: 'resolution', quality: 'quality', imageCount: 'n' };
export const EXPOSURE_LABELS: Record<string, string> = { ratio: '比例 / 尺寸', resolution: '分辨率', quality: '质量', imageCount: '数量' };
const BASE_OPTIONS: Record<string, string> = {
    ratio: '16:9; 9:16; 1:1; 4:3; 3:4; 1080x1920; 1920x1080',
    resolution: '1K; 2K; 4K', quality: 'low|Low; medium|Medium; high|High', imageCount: '1; 2; 3; 4',
};
const BASE_DEFAULTS: Record<string, string> = { ratio: '16:9', resolution: '2K', quality: 'high', imageCount: '1' };

function optionsToText(options?: Option[]) {
    return (options || []).map((option) => typeof option === 'object'
        ? option.label ? `${option.value}|${option.label}` : String(option.value)
        : String(option)).join('; ');
}

function parseOptions(text: string, original?: Control): Option[] {
    const sample = original?.options?.[0];
    const originalValue = typeof sample === 'object' ? sample.value : sample;
    const convert = (value: string) => {
        if (typeof originalValue === 'number' && value.trim() && Number.isFinite(Number(value))) return Number(value);
        if (typeof originalValue === 'boolean' && ['true', 'false'].includes(value)) return value === 'true';
        return value;
    };
    return text.split(/[;,\n]+/).map((item) => item.trim()).filter(Boolean).map((item) => {
        const index = item.indexOf('|');
        if (index > 0) {
            const value = convert(item.slice(0, index).trim());
            const label = item.slice(index + 1).trim();
            return label ? { value, label } : value;
        }
        return convert(item);
    });
}

export function parseModelConfigJson(text: string, modelValue: string): Model {
    const model = JSON.parse(text) as Model;
    if (!model || typeof model !== 'object' || Array.isArray(model)) throw new Error('模型配置必须是 JSON 对象');
    if (model.controls !== undefined && !Array.isArray(model.controls)) throw new Error('controls 必须是数组');
    if (model.controls?.some((control) => !control || typeof control.key !== 'string' || !control.key.trim())) {
        throw new Error('每个控件都需要有效的 key');
    }
    for (const field of ['defaults', 'payload', 'features', 'constraints', 'routes'] as const) {
        if (model[field] !== undefined && (!model[field] || typeof model[field] !== 'object' || Array.isArray(model[field]))) {
            throw new Error(`${field} 必须是对象`);
        }
    }
    return { ...model, value: modelValue };
}

export function createModelDraft(modelValue: string, model?: Model): ModelDraft {
    const controls = new Map((model?.controls || []).map((control) => [control.key, control]));
    const keys = Array.from(new Set([...BASE_KEYS, ...controls.keys()]));
    const payload = model?.payload || {};
    const fields = Object.fromEntries(keys.map((key) => {
        const control = controls.get(key);
        const mapped = Object.entries(payload).find(([, source]) => source === key)?.[0];
        return [key, {
            enabled: control ? true : !model,
            key, label: control?.label || EXPOSURE_LABELS[key] || key,
            requestField: key === 'imageCount' && mapped === 'count' ? 'n' : mapped || EXPOSURE_REQUEST_FIELDS[key] || key,
            type: control?.type || 'select',
            optionsText: control ? optionsToText(control.options) : BASE_OPTIONS[key] || '',
            defaultValue: String(model?.defaults?.[key] ?? (model ? '' : BASE_DEFAULTS[key]) ?? ''),
        } satisfies ExposureFieldDraft];
    }));
    return { label: model?.label || modelValue, controls: fields, original: model };
}

export function buildModelConfig(modelValue: string, draft = createModelDraft(modelValue)): Model {
    if (draft.advancedJson !== undefined) return parseModelConfigJson(draft.advancedJson, modelValue);
    const original = draft.original;
    const controls: Control[] = [];
    const defaults = { ...original?.defaults };
    const payload = { ...original?.payload };
    for (const [key, field] of Object.entries(draft.controls)) {
        const old = original?.controls?.find((control) => control.key === key);
        if (!field.enabled && !old) continue; // Keep fixed/hidden defaults that never had a UI control.
        delete defaults[key];
        for (const [target, source] of Object.entries(payload)) if (source === key) delete payload[target];
        if (!field.enabled) continue;
        const control: Control = { ...old, key, label: field.label.trim() || EXPOSURE_LABELS[key] || key, type: field.type };
        if (field.type === 'select') control.options = parseOptions(field.optionsText, old);
        if (field.defaultValue.trim()) {
            const match = control.options?.map((o) => typeof o === 'object' ? o.value : o)
                .find((o) => String(o) === field.defaultValue.trim());
            defaults[key] = field.type === 'boolean' ? field.defaultValue === 'true'
                : field.type === 'number' ? Number(field.defaultValue) : match ?? field.defaultValue.trim();
        }
        controls.push(control);
        payload[field.requestField.trim() || EXPOSURE_REQUEST_FIELDS[key] || key] = key;
    }
    const order = original?.controls?.map((control) => control.key) || [];
    controls.sort((a, b) => (order.includes(a.key) ? order.indexOf(a.key) : order.length) - (order.includes(b.key) ? order.indexOf(b.key) : order.length));
    return { ...original, value: modelValue, label: draft.label.trim() || modelValue, defaults, controls,
        features: { referenceImage: true, mask: false, ...original?.features }, payload };
}

export function configuredImageDetails(params: GenerateParams, models: Model[]) {
    const model = models.find((item) => item.value === params.model);
    const rows: Array<{ label: string; value: string }> = [];
    if (params.model) rows.push({ label: '模型', value: model?.label || params.model });
    const fallback = { ratio: '比例', resolution: '分辨率', quality: '画质', complexity: '复杂度', outputFormat: '输出格式', background: '背景' };
    const controls: Control[] = model?.controls || Object.entries(fallback).map(([key, label]) => ({ key, label }));
    for (const control of controls) {
        if (control.key === 'imageCount') continue;
        const value = params[control.key as keyof GenerateParams];
        if (value === undefined || value === '') continue;
        const option = control.options?.find((item) => String(typeof item === 'object' ? item.value : item) === String(value));
        const label = typeof option === 'object' ? option.label : undefined;
        rows.push({ label: control.label || control.key,
            value: label || (typeof value === 'boolean' ? value ? '开启' : '关闭' : String(value)),
        });
    }
    return rows;
}

type ImageDetail = { label: string; value: string; badgeClass?: string };

function formatSousakuModel(model: string) {
    const labels: Record<string, string> = {
        low: 'GPT Image 2.0 Low', medium: 'GPT Image 2.0 Medium', high: 'GPT Image 2.0 High',
        'gpt-image-2-4k': 'GPT Image 2.0 Medium', 'gpt-image-2-high-4k': 'GPT Image 2.0 High',
        'gpt-image-2-low': 'GPT Image 2.0 Low', 'gpt-image-2': 'GPT Image 2.0 Medium',
        'gpt-image-2-medium': 'GPT Image 2.0 Medium', 'gpt-image-2-high': 'GPT Image 2.0 High',
        'wan-image-2.7-pro': 'WAN Image 2.7 Pro', 'mj-image-v7': 'Midjourney V7', 'mj-image-niji-7': 'Midjourney Niji 7',
    };
    return labels[model] || model;
}

export function imageParameterDetails(providerId: string, params: GenerateParams, models: Model[] = [], actualSize?: string): ImageDetail[] {
    const rows: ImageDetail[] = [];
    const configured = models.some((model) => model.routes);
    const add = (label: string, value: string | undefined, badgeClass?: string) => {
        if (value) rows.push({ label, value, ...(badgeClass ? { badgeClass } : {}) });
    };
    if (configured) {
        add('实际尺寸', actualSize);
        return [...rows, ...configuredImageDetails(params, models)];
    }
    // Preserve historical labels and badge styles while sharing the same row renderer.
    if (params.quality && providerId !== 'openai') {
        const qualityLabels: Record<string, string> = { standard: '1K', medium: '2K', hd: '4K' };
        add('画质', providerId === 'nanobanana2' ? qualityLabels[params.quality] || params.quality
            : params.quality.charAt(0).toUpperCase() + params.quality.slice(1));
    }
    if (['openai', 'nanobanana2', 'apimart', 'cliproxy', 'sousaku', 'hotgen', 'kavilo', 'oiioii'].includes(providerId)) add('比例', params.ratio);
    add('实际尺寸', actualSize);
    if (providerId === 'nanobanana2') {
        const thinking = params.thinkingLevel || 'Minimal';
        add('思考', thinking, thinking === 'High' ? 'bg-amber-500/20 text-amber-400' : 'bg-gray-500/20 text-gray-400');
    }
    if (providerId === 'apimart') { add('模型', params.apimartModel); add('分辨率', params.resolution); }
    if (providerId === 'cliproxy') { add('模型', params.cliproxyModel); add('分辨率', params.resolution); }
    if (providerId === 'lovart') {
        const model = models.find((item) => item.value === params.model);
        add('模型', model?.label || params.model);
    }
    if (['sousaku', 'hotgen'].includes(providerId) && params.sousakuModel) add('模型', formatSousakuModel(params.sousakuModel));
    if (['sousaku', 'hotgen', 'kavilo', 'oiioii'].includes(providerId)) add('分辨率', params.resolution?.toUpperCase());
    if (['sousaku', 'hotgen'].includes(providerId) && params.sousakuAutoOptimize !== undefined) {
        add('自动优化', params.sousakuAutoOptimize ? '开启' : '关闭',
            params.sousakuAutoOptimize ? 'bg-emerald-500/20 text-emerald-400' : 'bg-gray-500/20 text-gray-400');
    }
    return rows;
}
