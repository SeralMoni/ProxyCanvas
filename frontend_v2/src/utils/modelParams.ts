import type { GenerateParams, ImageItem } from '../types';
import type { GenerationJob } from '../services/api';

// Older saved preferences and gallery entries use provider-specific keys.
export function modelParamKey(provider: string) {
    if (provider === 'apimart') return 'apimartModel';
    if (provider === 'cliproxy') return 'cliproxyModel';
    if (provider === 'sousaku' || provider === 'hotgen') return 'sousakuModel';
    return 'model';
}

export function modelIdFor(provider: string, params: GenerateParams) {
    const id = params.model || params[modelParamKey(provider)];
    return typeof id === 'string' ? id : '';
}

export function withModel(provider: string, params: GenerateParams, model: string): GenerateParams {
    return model ? { ...params, model, [modelParamKey(provider)]: model } : params;
}

export function modelLabel(id: string, models: Array<{ value: string; label?: string }> = []) {
    return models.find((model) => model.value === id)?.label || id;
}

const REQUEST_FIELDS = new Set(['prompt', 'n', 'number', 'mask_data', 'feather', 'max_attempts', 'provider']);
const PRIVATE_FIELD = /^(?:_|api_?key|authorization|cookie|(?:access_|refresh_)?token|password|secret)/i;

// Recovered results and live results must use the submitted parameters, never
// the currently selected model. Keep request bodies and private state out of the gallery.
export function galleryJobMetadata(
    job: Pick<GenerationJob, 'id' | 'provider' | 'params'>,
    submitted: GenerateParams = {},
): Pick<ImageItem, 'params' | 'jobId'> {
    const source = job.params || {};
    const fields = Object.fromEntries(Object.entries({ ...submitted, ...source }).filter(([key, value]) =>
        !PRIVATE_FIELD.test(key) && !REQUEST_FIELDS.has(key)
        && ['string', 'number', 'boolean'].includes(typeof value),
    ));
    const params: GenerateParams = { ...fields };
    const count = Number(params.imageCount ?? source.n ?? source.number);
    if (Number.isInteger(count) && count > 0) params.imageCount = count;
    const model = modelIdFor(job.provider, source) || modelIdFor(job.provider, submitted);
    return { jobId: job.id, params: withModel(job.provider, params, model) };
}

type Option = string | number | boolean | { value: string | number | boolean; label?: string };
type Schema = {
    defaults?: object;
    controls?: Array<{ key: string; options?: Option[] }>;
    constraints?: object;
    routes?: object;
};

const IDENTITY_KEYS = new Set(['model', 'apimartModel', 'cliproxyModel', 'sousakuModel', 'imageCount']);
const LEGACY_SCHEMA_KEYS = new Set(['ratio', 'size', 'quality', 'resolution', 'moderation', 'complexity', 'version', 'thinkingLevel', 'sousakuAutoOptimize', 'inputMaxEdge']);

export function sanitizeParamsForModel(params: GenerateParams, model?: Schema): GenerateParams {
    if (!model?.controls?.length) return params;
    const defaults = (model.defaults || {}) as Record<string, unknown>;
    const supported = new Set([...model.controls.map((c) => c.key), ...Object.keys(defaults)]);
    const next: Record<string, unknown> = Object.fromEntries(
        Object.entries(params).filter(([key]) => supported.has(key) || IDENTITY_KEYS.has(key)
            || (!model.routes && !LEGACY_SCHEMA_KEYS.has(key))),
    );
    for (const control of model.controls) {
        if (!control.options?.length || next[control.key] === undefined) continue;
        const options = control.options.map((o) => typeof o === 'object' ? o.value : o);
        const match = options.find((o) => model.routes
            ? String(o).toLowerCase() === String(next[control.key]).toLowerCase()
            : String(o) === String(next[control.key]));
        if (match !== undefined) {
            if (model.routes) next[control.key] = match;
        }
        else if (defaults[control.key] !== undefined && options.some((o) => String(o) === String(defaults[control.key]))) {
            next[control.key] = defaults[control.key];
        } else if (model.routes) next[control.key] = options[0];
    }
    const constraints = (model.constraints || {}) as {
        fixedImageCount?: number;
        resolutionByRatio?: Record<string, string[]>;
        outputFormatByBackground?: Record<string, string[]>;
    };
    if (constraints.fixedImageCount) next.imageCount = constraints.fixedImageCount;
    // Shared choices may be valid individually but not in combination on this model.
    const limits = constraints.resolutionByRatio;
    const ratio = String(next.ratio ?? defaults.ratio ?? '');
    const resolution = String(next.resolution ?? defaults.resolution ?? '');
    if (limits?.[resolution] && ratio && ratio !== 'auto' && !limits[resolution].includes(ratio)) {
        const choices = model.controls.find((control) => control.key === 'resolution')?.options || [];
        const values = choices.map((item) => String(typeof item === 'object' ? item.value : item));
        const preferred = String(defaults.resolution ?? '');
        const compatible = [preferred, ...values].find((value) =>
            values.includes(value) && (!limits[value] || limits[value].includes(ratio)));
        if (compatible) next.resolution = compatible;
    }
    const formats = constraints.outputFormatByBackground?.[String(next.background ?? defaults.background ?? '')];
    if (formats?.length && !formats.includes(String(next.outputFormat ?? defaults.outputFormat))) {
        next.outputFormat = formats[0];
    }
    return next as GenerateParams;
}
