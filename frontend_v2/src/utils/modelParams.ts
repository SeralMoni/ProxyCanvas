import type { GenerateParams } from '../types';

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
        outputFormatByBackground?: Record<string, string[]>;
    };
    if (constraints.fixedImageCount) next.imageCount = constraints.fixedImageCount;
    const formats = constraints.outputFormatByBackground?.[String(next.background ?? defaults.background ?? '')];
    if (formats?.length && !formats.includes(String(next.outputFormat ?? defaults.outputFormat))) {
        next.outputFormat = formats[0];
    }
    return next as GenerateParams;
}
