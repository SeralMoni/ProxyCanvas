import { Copy, MousePointerClick, Plus, RefreshCw, Search, ShieldCheck, ToggleLeft, ToggleRight, Trash2 } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import { addProviderAccounts, beginProviderOAuth, deleteProviderAccount, listProviderAccounts, openOiiOiiManualSignIn, refreshProviderAccount, updateProviderAccount, type ProviderAccount } from '../../services/api';
import { useProviders } from '../../hooks/useProviders';
import { providerById, providerLabel } from '../../utils/providers';

const statusLabel: Record<string, string> = {
    available: '可用',
    busy: '运行中',
    low_quota: '低额度',
    invalid: '失效',
    disabled: '停用',
    unknown: '余额未知',
    rate_limited: '限流中',
};

const statusTone: Record<string, string> = {
    available: 'bg-[var(--account-status-available-bg)] text-[var(--account-status-available-text)] border-[var(--account-status-available-border)]',
    busy: 'bg-blue-500/15 text-blue-300 border-blue-500/30',
    low_quota: 'bg-amber-500/15 text-amber-300 border-amber-500/30',
    invalid: 'bg-rose-500/15 text-rose-300 border-rose-500/30',
    disabled: 'bg-[var(--account-status-disabled-bg)] text-[var(--account-status-disabled-text)] border-[var(--account-status-disabled-border)]',
};

statusTone.unknown = statusTone.disabled;
statusTone.rate_limited = statusTone.low_quota;

const providers = ['sousaku', 'hotgen', 'weavy', 'kavilo', 'oiioii', 'wavespeed', 'lovart'];
const tokenManagedProviders = new Set(providers);
const ACCOUNT_PROVIDER_STORAGE_KEY = 'proxycanvas.accounts.provider';
const EMPTY_ACCOUNTS: ProviderAccount[] = [];

function initialProvider() {
    if (typeof window === 'undefined') return 'sousaku';
    const saved = window.localStorage.getItem(ACCOUNT_PROVIDER_STORAGE_KEY);
    return saved && providers.includes(saved) ? saved : 'sousaku';
}

function formatCredits(value: number) {
    return new Intl.NumberFormat('zh-CN').format(Math.round(value));
}

function formatBalance(value: number) {
    return new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 6 }).format(value);
}

function formatPlanLabel(value: unknown) {
    const text = String(value || '').trim();
    if (!text) return '';
    return text.charAt(0).toUpperCase() + text.slice(1).toLowerCase();
}

function accountPlanTags(account: ProviderAccount) {
    const providerName = String(account.provider || '').toLowerCase();
    const metadataPlan = formatPlanLabel(account.metadata?.package_level);
    const tags = [metadataPlan, ...(account.tags || []).map(formatPlanLabel)]
        .filter(Boolean)
        .filter((tag) => tag.toLowerCase() !== providerName && !providers.includes(tag.toLowerCase()));
    return Array.from(new Set(tags)).slice(0, 1);
}

function dailySignInLabel(value: unknown) {
    const status = String(value || '').trim();
    if (['claimed', 'already_claimed', 'skipped'].includes(status)) return '已签到';
    return '未签到';
}

export function AccountsPage() {
    const [provider, setProvider] = useState(initialProvider);
    const currentProvider = useRef(provider);
    const pendingList = useRef<{ removedIds: Set<string> } | null>(null);
    const [loadedAccounts, setAccounts] = useState<ProviderAccount[] | null>(null);
    const accounts = loadedAccounts ?? EMPTY_ACCOUNTS;
    const [query, setQuery] = useState('');
    const [status, setStatus] = useState('all');
    const [refreshing, setRefreshing] = useState(false);
    const [adding, setAdding] = useState(false);
    const [refreshingAccountId, setRefreshingAccountId] = useState<string | null>(null);
    const [signingAccountId, setSigningAccountId] = useState<string | null>(null);
    const [deletingAccounts, setDeletingAccounts] = useState<Set<string>>(() => new Set());
    const { providers: runtimeProviders } = useProviders();
    const useOAuth = providerById(runtimeProviders, provider)?.accountAuth === 'oauth';

    useEffect(() => {
        window.localStorage.setItem(ACCOUNT_PROVIDER_STORAGE_KEY, provider);
    }, [provider]);

    const load = async (options?: { refresh?: boolean }) => {
        if (currentProvider.current !== provider) return;
        const request = { removedIds: new Set<string>() };
        pendingList.current = request;
        if (options?.refresh) setRefreshing(true);
        try {
            const response = await listProviderAccounts(provider, options);
            if (pendingList.current === request && response.success) {
                setAccounts((response.data || []).filter((account) => !request.removedIds.has(account.id)));
            }
        } finally {
            if (pendingList.current === request) {
                pendingList.current = null;
                setRefreshing(false);
            }
        }
    };

    const selectProvider = (nextProvider: string) => {
        if (nextProvider === currentProvider.current) return;
        currentProvider.current = nextProvider;
        pendingList.current = null;
        setAccounts(null);
        setRefreshing(false);
        setProvider(nextProvider);
    };

    const handleAddAccounts = async () => {
        if (useOAuth) {
            const popup = window.open('about:blank', '_blank');
            if (!popup) {
                window.alert('浏览器拦截了授权窗口');
                return;
            }
            popup.opener = null;
            setAdding(true);
            try {
                const response = await beginProviderOAuth(provider);
                if (!response.success || !response.authorization_url) {
                    throw new Error(response.error?.message || '打开授权失败');
                }
                popup.location.replace(response.authorization_url);
            } catch (error) {
                popup.close();
                window.alert(error instanceof Error ? error.message : '打开授权失败');
            } finally {
                setAdding(false);
            }
            return;
        }
        const promptText = provider === 'wavespeed'
            ? '粘贴 WaveSpeed API Key，每行一个：'
            : provider === 'weavy'
            ? '粘贴 Weavy Firebase 登录态 JSON（IndexedDB 里的 authUser 对象或精简账号 JSON）：'
            : provider === 'kavilo'
                ? '粘贴 Kavilo Clerk curl capture 或精简账号 JSON（client_token + session_id，可带 referral_code）：'
                : provider === 'oiioii'
                    ? '粘贴 OiiOii Supabase 登录态 JSON（sb-spb-auth-token）或精简账号 JSON：'
                    : `粘贴 ${providerLabel(provider, runtimeProviders)} token，多个 token 可用换行、逗号或分号分隔：`;
        const tokens = window.prompt(promptText);
        if (!tokens?.trim()) return;
        setAdding(true);
        try {
            const response = await addProviderAccounts(tokens, provider);
            if (!response.success) {
                window.alert(response.error?.message || '导入失败');
                return;
            }
            window.alert(`导入完成：新增 ${response.added || 0} 个账号，跳过重复 ${response.skipped || 0} 个。`);
            await load({ refresh: false });
        } finally {
            setAdding(false);
        }
    };

    const handleCopyAccount = async (account: ProviderAccount) => {
        const meta = account.metadata || {};
        const shareCode = String(meta.share_code || '');
        const kaviloReferralCode = String(meta.referral_code || '');
        const kaviloReferralPath = String(meta.referral_path || '');
        const hasInvitation = ['sousaku', 'hotgen', 'kavilo'].includes(provider);
        const invitationCode = provider === 'kavilo' ? kaviloReferralCode : shareCode;
        const invitationUrl = provider === 'kavilo'
            ? kaviloReferralPath ? `https://www.kavilocreativeai.app${kaviloReferralPath}` : ''
            : shareCode ? `https://${provider === 'hotgen' ? 'hotgen.ai' : 'sousaku.ai'}/zh-CN/signin?share_code=${shareCode}` : '';
        const lines = [
            `账号：${account.label}`,
            meta.email ? `邮箱：${meta.email}` : '',
            meta.user_id ? `用户ID：${meta.user_id}` : '',
            `状态：${statusLabel[account.status] || account.status}`,
            `额度：${account.quota?.remaining ?? '-'} ${account.quota?.unit || ''}`,
            hasInvitation ? `邀请码：${invitationCode || '-'}` : '',
            hasInvitation && invitationUrl ? `邀请链接：${invitationUrl}` : '',
            `Token：${meta.token_masked || '-'}`,
        ].filter(Boolean);
        try {
            await navigator.clipboard.writeText(lines.join('\n'));
        } catch {
            window.prompt('复制账号信息：', lines.join('\n'));
        }
    };

    const handleToggleAccount = async (account: ProviderAccount) => {
        if (!tokenManagedProviders.has(provider)) return;
        const disabled = account.status !== 'disabled';
        const response = await updateProviderAccount(account.id, { disabled }, provider);
        if (!response.success) {
            window.alert(response.error?.message || '账号状态更新失败');
            return;
        }
        await load();
    };

    const handleRefreshAccount = async (account: ProviderAccount) => {
        if (!tokenManagedProviders.has(provider)) return;
        setRefreshingAccountId(account.id);
        try {
            const response = await refreshProviderAccount(account.id, provider);
            if (!response.success) {
                window.alert(response.error?.message || '账号刷新失败');
                return;
            }
            await load();
        } finally {
            setRefreshingAccountId(null);
        }
    };

    const handleOpenOiiOiiSignIn = async (account: ProviderAccount) => {
        if (provider !== 'oiioii') return;
        setSigningAccountId(account.id);
        try {
            const response = await openOiiOiiManualSignIn(account.id);
            if (!response.success) {
                window.alert(response.error?.message || '打开签到浏览器失败');
                return;
            }
            await load();
        } finally {
            setSigningAccountId(null);
        }
    };

    const handleDeleteAccount = async (account: ProviderAccount) => {
        if (!tokenManagedProviders.has(provider) || account.provider !== provider || currentProvider.current !== provider) return;
        const key = `${provider}/${account.id}`;
        if (deletingAccounts.has(key)) return;
        setDeletingAccounts((items) => new Set(items).add(key));
        try {
            const response = await deleteProviderAccount(account.id, provider);
            if (currentProvider.current !== provider) return;
            const message = response.error?.message || '';
            const alreadyAbsent = response.status === 404 && ['账号不存在', 'account not found', 'account token not found'].includes(message);
            if (!response.success && !alreadyAbsent) {
                window.alert(message || '账号删除失败');
                return;
            }
            pendingList.current?.removedIds.add(account.id);
            setAccounts((items) => items?.filter((item) => item.id !== account.id) ?? null);
        } catch {
            if (currentProvider.current === provider) window.alert('账号删除失败');
        } finally {
            setDeletingAccounts((items) => {
                const pending = new Set(items);
                pending.delete(key);
                return pending;
            });
        }
    };

    useEffect(() => {
        void Promise.resolve().then(() => load());
        return () => { pendingList.current = null; };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [provider]);

    useEffect(() => {
        if (!useOAuth) return;
        const refresh = () => { void load(); };
        window.addEventListener('focus', refresh);
        return () => window.removeEventListener('focus', refresh);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [provider, useOAuth]);

    const filtered = useMemo(() => {
        return accounts.filter((account) => {
            if (status !== 'all' && account.status !== status) return false;
            const text = `${account.label} ${account.provider} ${account.tags?.join(' ')} ${JSON.stringify(account.metadata || {})}`.toLowerCase();
            return !query || text.includes(query.toLowerCase());
        });
    }, [accounts, query, status]);

    const totals = {
        available: accounts.filter((a) => a.status === 'available').length,
        busy: accounts.filter((a) => a.status === 'busy').length,
        low: accounts.filter((a) => a.status === 'low_quota').length,
        invalid: accounts.filter((a) => a.status === 'invalid').length,
        disabled: accounts.filter((a) => a.status === 'disabled').length,
        unknown: accounts.filter((a) => a.status === 'unknown').length,
        rateLimited: accounts.filter((a) => a.status === 'rate_limited').length,
    };
    const isCurrencyProvider = accounts.some((account) => account.quota?.unit === 'USD');

    const summary = useMemo(() => {
        const totalCredits = accounts.reduce((sum, account) => {
            const value = Number(account.quota?.remaining ?? account.quota?.total ?? 0);
            return Number.isFinite(value) ? sum + value : sum;
        }, 0);
        return {
            accountCount: accounts.length,
            availableCount: accounts.filter((account) => account.status === 'available').length,
            totalCredits,
        };
    }, [accounts]);

    return (
        <section className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-card)] p-4">
            <div className="mb-4 flex flex-wrap items-center gap-3">
                <div>
                    <div className="text-lg font-semibold text-[var(--text-primary)]">账号池</div>
                    <div className="text-xs text-[var(--text-muted)]">通用 Provider 账号管理</div>
                </div>
                <div className="ml-auto flex rounded-full border border-[var(--border-subtle)] bg-[var(--bg-secondary)] p-1">
                    {providers.map((item) => (
                        <button
                            key={item}
                            onClick={() => selectProvider(item)}
                            className={`rounded-full px-3 py-1.5 text-sm capitalize transition-colors ${provider === item ? 'bg-[var(--accent-primary)] text-white' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                        >
                            {providerLabel(item, runtimeProviders)}
                        </button>
                    ))}
                </div>
                <button
                    onClick={() => void handleAddAccounts()}
                    disabled={adding || !tokenManagedProviders.has(provider)}
                    className="inline-flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--accent-primary)] px-3 py-2 text-sm text-white hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50"
                >
                    <Plus className="h-4 w-4" />
                    {adding ? '导入中...' : '添加账号'}
                </button>
                <button
                    onClick={() => void load({ refresh: true })}
                    disabled={refreshing || !tokenManagedProviders.has(provider)}
                    className="inline-flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-50"
                >
                    <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} />
                    {refreshing ? '刷新中...' : '刷新全部账号'}
                </button>
            </div>

            <div className="mb-4 grid grid-cols-1 gap-3 md:grid-cols-3">
                {[
                    ['账号数', summary.accountCount, '个'],
                    ['可用账号', summary.availableCount, '个'],
                    isCurrencyProvider ? ['余额未知', totals.unknown, '个'] : ['总额度', formatCredits(summary.totalCredits), 'credits'],
                ].map(([label, value, unit]) => (
                    <div key={label} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-secondary)] px-4 py-3">
                        <div className="text-xs text-[var(--text-muted)]">{label}</div>
                        <div className="mt-1 flex items-baseline gap-2">
                            <span className="font-mono text-2xl font-semibold text-[var(--text-primary)]">{value}</span>
                            <span className="text-xs text-[var(--text-muted)]">{unit}</span>
                        </div>
                    </div>
                ))}
            </div>

            <div className="mb-4 flex flex-wrap items-center gap-3">
                <div className="relative min-w-72 flex-1">
                    <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--text-muted)]" />
                    <input
                        value={query}
                        onChange={(e) => setQuery(e.target.value)}
                        placeholder="搜索账号..."
                        className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-secondary)] py-2 pl-9 pr-3 text-sm text-[var(--text-primary)] outline-none transition-colors focus:border-[var(--accent-primary)]"
                    />
                </div>
                {[
                    ['all', `全部 ${accounts.length}`],
                    ['available', `可用 ${totals.available}`],
                    ['busy', `运行中 ${totals.busy}`],
                    ['low_quota', `低额度 ${totals.low}`],
                    ['invalid', `失效 ${totals.invalid}`],
                    ['disabled', `停用 ${totals.disabled}`],
                    ...(totals.unknown || status === 'unknown' ? [['unknown', `余额未知 ${totals.unknown}`]] : []),
                    ...(totals.rateLimited || status === 'rate_limited' ? [['rate_limited', `限流 ${totals.rateLimited}`]] : []),
                ].map(([value, label]) => (
                    <button
                        key={value}
                        onClick={() => setStatus(value)}
                        className={`rounded-full px-3 py-1.5 text-sm transition-colors ${status === value ? 'bg-[var(--accent-primary)] text-white' : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                    >
                        {label}
                    </button>
                ))}
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
                {filtered.map((account) => {
                    const remainingRaw = account.quota?.remaining == null ? Number.NaN : Number(account.quota.remaining);
                    const isCurrency = account.quota?.unit === 'USD';
                    const remaining = Number.isFinite(remainingRaw) ? remainingRaw : 0;
                    const fixedTotal = provider === 'weavy' ? 200 : provider === 'kavilo' ? 600 : provider === 'oiioii' ? 200 : provider === 'sousaku' || provider === 'hotgen' ? 224 : undefined;
                    const totalRaw = Number(account.quota?.total);
                    const total = Math.max(remaining, fixedTotal ?? (Number.isFinite(totalRaw) && totalRaw > 0 ? totalRaw : 224));
                    const percent = total > 0 ? Math.max(0, Math.min(100, Math.round((remaining / total) * 100))) : 0;
                    const meta = account.metadata || {};
                    const planTags = accountPlanTags(account);
                    return (
                        <article key={account.id} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-secondary)] p-4 transition-colors hover:border-[var(--text-muted)]">
                            <div className="mb-3 flex items-start justify-between gap-3">
                                <div className="min-w-0">
                                    <div className="truncate text-base font-semibold text-[var(--text-primary)]">{account.label}</div>
                                    <div className="mt-1 flex flex-wrap items-center gap-1.5">
                                        {planTags.map((tag) => (
                                            <span key={tag} className="rounded-full bg-[var(--account-plan-bg)] px-2 py-0.5 text-xs text-[var(--account-plan-text)]">{tag}</span>
                                        ))}
                                    </div>
                                </div>
                                <span className={`shrink-0 rounded-full border px-2 py-1 text-xs ${statusTone[account.status] || statusTone.disabled}`}>
                                    {statusLabel[account.status] || account.status}
                                </span>
                            </div>

                            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-card)] p-3">
                                <div className="mb-2 flex items-center justify-between text-sm">
                                    <span className="text-[var(--text-muted)]">{isCurrency ? '余额' : '额度'}</span>
                                    <span className="font-mono text-[var(--account-credit-text)]">{Number.isFinite(remainingRaw) ? isCurrency ? formatBalance(remaining) : remaining : '-'} {account.quota?.unit || ''}</span>
                                </div>
                                {!isCurrency && (
                                    <div className="h-2 overflow-hidden rounded-full bg-[var(--account-progress-track)]">
                                        <div className="h-full rounded-full bg-[var(--account-progress-fill)]" style={{ width: `${percent}%` }} />
                                    </div>
                                )}
                                <div className="mt-3 grid grid-cols-2 gap-2 text-xs text-[var(--text-secondary)]">
                                    <div>当前任务：{account.running_jobs || 0}</div>
                                    {provider === 'kavilo'
                                        ? <div>邀请码：{String(meta.referral_code || '-')}</div>
                                        : ['sousaku', 'hotgen'].includes(provider) && <div>邀请码：{String(meta.share_code || '-')}</div>}
                                    {provider === 'oiioii' && <div>签到：{dailySignInLabel(meta.daily_sign_in_status)}</div>}
                                    <div className="col-span-2 truncate">Token：{String(meta.token_masked || '-')}</div>
                                    {isCurrency && !!meta.last_error && <div className="col-span-2 truncate text-[var(--text-muted)]" title={String(meta.last_error)}>{String(meta.last_error)}</div>}
                                </div>
                            </div>

                            <div className="mt-3 flex items-center justify-between">
                                <div className="flex items-center gap-1 text-xs text-[var(--text-muted)]">
                                    <ShieldCheck className="h-3.5 w-3.5" />
                                    {(isCurrency ? meta.balance_checked_at : account.last_used_at) ? new Date(String(isCurrency ? meta.balance_checked_at : account.last_used_at)).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '未记录'}
                                </div>
                                <div className="flex items-center gap-1 text-[var(--text-muted)]">
                                    <button
                                        className="rounded p-1.5 hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
                                        title="刷新此账号"
                                        disabled={!tokenManagedProviders.has(provider) || !!refreshingAccountId}
                                        onClick={() => void handleRefreshAccount(account)}
                                    >
                                        <RefreshCw className={`h-4 w-4 ${refreshingAccountId === account.id ? 'animate-spin' : ''}`} />
                                    </button>
                                    {provider === 'oiioii' && (
                                        <button
                                            className="rounded p-1.5 hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
                                            title="手动签到"
                                            disabled={!!signingAccountId}
                                            onClick={() => void handleOpenOiiOiiSignIn(account)}
                                        >
                                            <MousePointerClick className={`h-4 w-4 ${signingAccountId === account.id ? 'animate-pulse' : ''}`} />
                                        </button>
                                    )}
                                    <button
                                        className="rounded p-1.5 hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)]"
                                        title="复制账号信息"
                                        onClick={() => void handleCopyAccount(account)}
                                    >
                                        <Copy className="h-4 w-4" />
                                    </button>
                                    <button
                                        className="rounded p-1.5 hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-40"
                                        title={account.status === 'disabled' ? '启用账号' : '停用账号'}
                                        disabled={!tokenManagedProviders.has(provider)}
                                        onClick={() => void handleToggleAccount(account)}
                                    >
                                        {account.status === 'disabled' ? <ToggleRight className="h-4 w-4" /> : <ToggleLeft className="h-4 w-4" />}
                                    </button>
                                    <button
                                        className="rounded p-1.5 hover:bg-[var(--bg-card-hover)] hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-40"
                                        title={meta.delete_blocked ? '账号仍绑定未完成任务，请先停用' : '删除账号'}
                                        disabled={!tokenManagedProviders.has(provider) || !!meta.delete_blocked || deletingAccounts.has(`${provider}/${account.id}`)}
                                        onClick={() => void handleDeleteAccount(account)}
                                    >
                                        <Trash2 className="h-4 w-4" />
                                    </button>
                                </div>
                            </div>
                        </article>
                    );
                })}
            </div>
            {loadedAccounts && !filtered.length && (
                <div className="rounded-xl border border-dashed border-[var(--border-subtle)] p-12 text-center text-sm text-[var(--text-muted)]">
                    当前 Provider 暂无账号数据
                </div>
            )}
        </section>
    );
}
