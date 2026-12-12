import catalog from '../../../config/provider_catalog.json';
import type { RuntimeProvider } from '../services/api';
import type { ImageItem } from '../types';

type ProviderId = ImageItem['apiType'] | string;
type ProviderInfo = Pick<RuntimeProvider, 'id' | 'label' | 'accountAuth' | 'accountPrompt' | 'badgeClass'
    | 'badgeColor' | 'accountsManaged' | 'accountCreditCapacity'> & { enabled?: boolean };

// Keep the selected channel stable while the runtime registry loads.
const defaults: ProviderInfo[] = Object.entries(catalog).map(([id, info]) => ({
    id, ...info, accountsManaged: 'accountAuth' in info,
}));

export function providerById(providers: RuntimeProvider[], providerId: ProviderId) {
    const id = String(providerId || '').toLowerCase();
    return providers.find((provider) => provider.id.toLowerCase() === id);
}

function providerInfo(id: ProviderId, providers: RuntimeProvider[]): ProviderInfo | undefined {
    return providerById(providers, id) || defaults.find((item) => item.id === String(id).toLowerCase());
}

export function providerLabel(providerId: ProviderId, providers: RuntimeProvider[] = []) {
    return providerInfo(providerId, providers)?.label || (providerId === 'other' ? 'Other' : providerId || '-');
}

export function providerBadgeClass(id: ProviderId, providers: RuntimeProvider[]) {
    if (id === 'other') return 'bg-yellow-500/20 text-yellow-400';
    return providerInfo(id, providers)?.badgeClass || 'bg-zinc-500/20 text-zinc-300';
}

export function providerBadgeStyle(id: ProviderId, providers: RuntimeProvider[]) {
    const provider = providerInfo(id, providers);
    const color = provider?.badgeColor;
    if (provider?.badgeClass || !color || !/^#[0-9a-fA-F]{6}$/.test(color)) return undefined;
    return { color, backgroundColor: `${color}26` };
}

export function accountProviders(providers: RuntimeProvider[] = []): ProviderInfo[] {
    return (providers.length ? providers : defaults).filter((provider) => provider.accountsManaged);
}

function option(provider: ProviderInfo) {
    return { value: provider.id, label: provider.label || provider.id };
}

export function generationProviderOptions(providers: RuntimeProvider[]) {
    const enabled = providers.filter((item) => item.enabled !== false);
    return (enabled.length ? enabled : defaults).map(option);
}

export function importProviderOptions(providers: RuntimeProvider[]) {
    return [{ value: 'other', label: 'Other' }, ...(providers.length ? providers : defaults).map(option)];
}
