import { Search, Calendar, Star, Tag, ChevronRight, ChevronDown, ImagePlus, Check } from 'lucide-react';
import { AnimatePresence } from 'framer-motion';
import { useStore } from '../../store';
import { format, parseISO } from 'date-fns';
import { zhCN } from 'date-fns/locale';
import { useState, useMemo, useCallback, useEffect, useRef } from 'react';
import type { ImageItem } from '../../types';
import { SettingsPanel } from '../features/SettingsPanel';
import { ImportGalleryModal } from '../features/ImportGalleryModal';

// ─── Types for grouped date structure ───────────────────────────
interface DayEntry {
    day: string;    // 'dd'
    dateStr: string; // Local calendar date: yyyy-MM-dd.
    count: number;
}

interface MonthGroup {
    month: string;  // 'MM'
    label: string;  // '2月'
    count: number;
    days: DayEntry[];
}

interface YearGroup {
    year: string;   // 'yyyy'
    label: string;  // '2026年'
    count: number;
    months: MonthGroup[];
}

// ─── Helper: build grouped date structure from images ───────────
function buildGroupedDates(images: ImageItem[]): YearGroup[] {
    const yearMap = new Map<string, Map<string, Map<string, number>>>();

    images.forEach((img) => {
        const d = new Date(img.createdAt);
        const yyyy = format(d, 'yyyy');
        const mm = format(d, 'MM');
        const dd = format(d, 'dd');

        if (!yearMap.has(yyyy)) yearMap.set(yyyy, new Map());
        const monthMap = yearMap.get(yyyy)!;
        if (!monthMap.has(mm)) monthMap.set(mm, new Map());
        const dayMap = monthMap.get(mm)!;
        dayMap.set(dd, (dayMap.get(dd) || 0) + 1);
    });

    const years: YearGroup[] = [];
    // Sort years descending
    for (const yyyy of [...yearMap.keys()].sort().reverse()) {
        const monthMap = yearMap.get(yyyy)!;
        let yearCount = 0;
        const months: MonthGroup[] = [];

        // Sort months descending
        for (const mm of [...monthMap.keys()].sort().reverse()) {
            const dayMap = monthMap.get(mm)!;
            let monthCount = 0;
            const days: DayEntry[] = [];

            // Sort days descending
            for (const dd of [...dayMap.keys()].sort().reverse()) {
                const count = dayMap.get(dd)!;
                days.push({ day: dd, dateStr: `${yyyy}-${mm}-${dd}`, count });
                monthCount += count;
            }

            months.push({
                month: mm,
                label: `${parseInt(mm)}月`,
                count: monthCount,
                days,
            });
            yearCount += monthCount;
        }

        years.push({
            year: yyyy,
            label: `${yyyy}年`,
            count: yearCount,
            months,
        });
    }

    return years;
}

// ─── DatePickerDropdown sub-component ───────────────────────────
function DatePickerDropdown({
    groupedDates,
    selectedDates,
    onSelectDates,
    onClear,
}: {
    groupedDates: YearGroup[];
    selectedDates: string[];
    onSelectDates: (dates: string[], multi: boolean) => void;
    onClear: () => void;
}) {
    // Default: expand the most recent year and its most recent month
    const defaultYear = groupedDates[0]?.year ?? '';
    const defaultMonth = groupedDates[0]?.months[0]
        ? `${defaultYear}-${groupedDates[0].months[0].month}`
        : '';

    const [expandedYears, setExpandedYears] = useState<Set<string>>(
        () => new Set(defaultYear ? [defaultYear] : [])
    );
    const [expandedMonths, setExpandedMonths] = useState<Set<string>>(
        () => new Set(defaultMonth ? [defaultMonth] : [])
    );

    const toggleYear = useCallback((year: string) => {
        setExpandedYears((prev) => {
            const next = new Set(prev);
            if (next.has(year)) next.delete(year);
            else next.add(year);
            return next;
        });
    }, []);

    const toggleMonth = useCallback((key: string) => {
        setExpandedMonths((prev) => {
            const next = new Set(prev);
            if (next.has(key)) next.delete(key);
            else next.add(key);
            return next;
        });
    }, []);

    const selectedDateSet = useMemo(() => new Set(selectedDates), [selectedDates]);
    const selectionState = (dates: string[]): boolean | 'mixed' => {
        const selectedCount = dates.filter((date) => selectedDateSet.has(date)).length;
        return selectedCount === 0 ? false : selectedCount === dates.length ? true : 'mixed';
    };
    const rowClassName = (selection: boolean | 'mixed', grouped = false) =>
        `flex w-full items-center gap-1.5 py-1.5 text-sm transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-[var(--border-accent)] ${grouped && selection === true ? '' : 'rounded-lg'} ${selection === true
            ? `${grouped ? '' : 'bg-[var(--option-bg-active)]'} text-[var(--accent-primary)]`
            : selection === 'mixed'
                ? 'text-[var(--accent-primary)] hover:bg-[var(--bg-card-hover)]'
                : 'text-[var(--text-secondary)] hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)]'}`;
    const selectionIndicator = (selection: boolean | 'mixed') => (
        <span className="flex h-3.5 w-3.5 shrink-0 items-center justify-center" aria-hidden="true">
            {selection === true && <Check className="h-3.5 w-3.5" />}
            {selection === 'mixed' && <span className="h-2 w-2 rounded-[1px] bg-current" />}
        </span>
    );

    return (
        <div className="absolute left-1/2 top-full mt-2 min-w-[210px] max-h-[26rem] -translate-x-1/2 select-none overflow-y-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-popover)] p-2 shadow-[var(--shadow-card)] backdrop-blur-xl animate-fade-in">
            {/* Clear filter */}
            <button
                onClick={onClear}
                className="mb-1 flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-sm text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)]"
            >
                <span>全部日期</span>
                {selectedDates.length > 0 && (
                    <span className="rounded-full bg-[var(--accent-primary)]/15 px-2 py-0.5 text-xs text-[var(--accent-primary)]">
                        {selectedDates.length}
                    </span>
                )}
            </button>
            <div className="my-1 h-px bg-[var(--border-subtle)]" />

            {groupedDates.map((yearGroup) => {
                const yearExpanded = expandedYears.has(yearGroup.year);
                const yearDates = yearGroup.months.flatMap((month) => month.days.map((day) => day.dateStr));
                const yearSelection = selectionState(yearDates);
                return (
                    <div key={yearGroup.year} className="mt-1 flex flex-col gap-1">
                        {/* Year row */}
                        <button
                            onClick={(event) => {
                                if (event.ctrlKey || event.metaKey) {
                                    onSelectDates(yearDates, true);
                                } else {
                                    toggleYear(yearGroup.year);
                                }
                            }}
                            aria-expanded={yearExpanded}
                            aria-pressed={yearSelection}
                            className={`${rowClassName(yearSelection)} px-3 font-medium`}
                        >
                            {yearExpanded
                                ? <ChevronDown className="w-3.5 h-3.5 text-[var(--text-muted)] shrink-0" />
                                : <ChevronRight className="w-3.5 h-3.5 text-[var(--text-muted)] shrink-0" />}
                            <span className="flex-1 text-left">{yearGroup.label}</span>
                            <span className="text-xs text-[var(--text-muted)] tabular-nums">
                                {yearGroup.count}
                            </span>
                            {selectionIndicator(yearSelection)}
                        </button>

                        {/* Months */}
                        {yearExpanded && yearGroup.months.map((monthGroup) => {
                            const monthKey = `${yearGroup.year}-${monthGroup.month}`;
                            const monthExpanded = expandedMonths.has(monthKey);
                            const monthDates = monthGroup.days.map((day) => day.dateStr);
                            const monthSelection = selectionState(monthDates);
                            // Adjacent selected rows share one background and outline.
                            const dayGroups: { selected: boolean; days: DayEntry[] }[] = [];
                            monthGroup.days.forEach((day) => {
                                const selected = selectedDateSet.has(day.dateStr);
                                const previous = dayGroups[dayGroups.length - 1];
                                if (previous?.selected === selected) {
                                    previous.days.push(day);
                                } else {
                                    dayGroups.push({ selected, days: [day] });
                                }
                            });
                            return (
                                <div key={monthKey} className="flex flex-col gap-1">
                                    {/* Month row */}
                                    <button
                                        onClick={(event) => {
                                            if (event.ctrlKey || event.metaKey) {
                                                onSelectDates(monthDates, true);
                                            } else {
                                                toggleMonth(monthKey);
                                            }
                                        }}
                                        aria-expanded={monthExpanded}
                                        aria-pressed={monthSelection}
                                        className={`${rowClassName(monthSelection)} pl-7 pr-3`}
                                    >
                                        {monthExpanded
                                            ? <ChevronDown className="w-3 h-3 text-[var(--text-muted)] shrink-0" />
                                            : <ChevronRight className="w-3 h-3 text-[var(--text-muted)] shrink-0" />}
                                        <span className="flex-1 text-left">{monthGroup.label}</span>
                                        <span className="text-xs text-[var(--text-muted)] tabular-nums">
                                            {monthGroup.count}
                                        </span>
                                        {selectionIndicator(monthSelection)}
                                    </button>

                                    {/* Days */}
                                    {monthExpanded && (
                                        <div className="flex flex-col gap-1">
                                            {dayGroups.map((group) => (
                                                <div
                                                    key={group.days[0].dateStr}
                                                    className={group.selected
                                                        ? 'overflow-hidden rounded-lg bg-[var(--option-bg-active)] ring-1 ring-inset ring-[var(--border-accent)]'
                                                        : undefined}
                                                >
                                                    {group.days.map((dayEntry) => (
                                                        <button
                                                            key={dayEntry.dateStr}
                                                            onClick={(event) => onSelectDates([dayEntry.dateStr], event.ctrlKey || event.metaKey)}
                                                            aria-pressed={group.selected}
                                                            className={`${rowClassName(group.selected, true)} pl-14 pr-3`}
                                                        >
                                                            <span className="flex-1 text-left">{parseInt(dayEntry.day)}日</span>
                                                            <span className="text-xs text-[var(--text-muted)] tabular-nums">
                                                                {dayEntry.count}
                                                            </span>
                                                            {selectionIndicator(group.selected)}
                                                        </button>
                                                    ))}
                                                </div>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                );
            })}
        </div>
    );
}

// ─── TopNav main component ──────────────────────────────────────
export function TopNav() {
    const filters = useStore((s) => s.filters);
    const setSearchQuery = useStore((s) => s.setSearchQuery);
    const setSelectedDates = useStore((s) => s.setSelectedDates);
    const setSelectedTags = useStore((s) => s.setSelectedTags);
    const toggleFavoritesOnly = useStore((s) => s.toggleFavoritesOnly);
    const allTags = useStore((s) => s.allTags);
    const images = useStore((s) => s.images);
    const backendCapabilities = useStore((s) => s.backendCapabilities);

    const [showCalendar, setShowCalendar] = useState(false);
    const [draftDates, setDraftDates] = useState<string[]>([]);
    const draftDatesRef = useRef<string[]>([]);
    const dateFilterRef = useRef<HTMLDivElement>(null);
    const [showTagFilter, setShowTagFilter] = useState(false);
    const [showImportModal, setShowImportModal] = useState(false);
    const [showImportHint, setShowImportHint] = useState(false);

    // Build grouped date structure
    const groupedDates = useMemo(() => buildGroupedDates(images), [images]);

    const closeCalendar = useCallback(() => {
        setSelectedDates(draftDatesRef.current);
        setShowCalendar(false);
    }, [setSelectedDates]);

    const handleCalendarToggle = useCallback(() => {
        if (showCalendar) {
            closeCalendar();
            return;
        }
        const dates = [...filters.selectedDates];
        draftDatesRef.current = dates;
        setDraftDates(dates);
        setShowCalendar(true);
    }, [closeCalendar, filters.selectedDates, showCalendar]);

    const handleSelectDates = useCallback((selected: string[], multi: boolean) => {
        if (selected.length === 0) return;
        if (multi) {
            const current = new Set(draftDatesRef.current);
            const remove = selected.every((date) => current.has(date));
            selected.forEach((date) => {
                if (remove) current.delete(date);
                else current.add(date);
            });
            const dates = [...current].sort();
            draftDatesRef.current = dates;
            setDraftDates(dates);
            return;
        }
        const dates = [...new Set(selected)].sort();
        draftDatesRef.current = dates;
        setDraftDates(dates);
        setSelectedDates(dates);
        setShowCalendar(false);
    }, [setSelectedDates]);

    const handleClearDate = useCallback(() => {
        draftDatesRef.current = [];
        setDraftDates([]);
        setSelectedDates([]);
        setShowCalendar(false);
    }, [setSelectedDates]);

    useEffect(() => {
        if (!showCalendar) return;
        const handleOutsideClick = (event: PointerEvent) => {
            if (event.target instanceof Node && !dateFilterRef.current?.contains(event.target)) {
                closeCalendar();
            }
        };
        document.addEventListener('pointerdown', handleOutsideClick);
        return () => document.removeEventListener('pointerdown', handleOutsideClick);
    }, [closeCalendar, showCalendar]);

    return (
        <nav className="sticky top-0 z-40 border-b border-[var(--border-subtle)] bg-[var(--bg-nav)] backdrop-blur-xl">
            <div className="mx-auto max-w-[1800px] px-4 py-3 md:px-6">
                <div className="flex items-center gap-3">
                    {/* Search */}
                    <div className="relative min-w-0 flex-1 md:max-w-xl">
                        <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]" />
                        <input
                            type="text"
                            placeholder="搜索 Prompt..."
                            value={filters.searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            className="w-full pl-10 pr-4 py-2 rounded-lg bg-[var(--bg-secondary)] border border-[var(--border-subtle)] text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-primary)] transition-colors"
                        />
                    </div>

                    {/* Date Filter */}
                    <div ref={dateFilterRef} className="relative">
                        <button
                            onClick={handleCalendarToggle}
                            aria-expanded={showCalendar}
                            className={`flex items-center gap-2 px-3 py-2 rounded-lg border transition-colors ${filters.selectedDates.length > 0
                                ? 'bg-[var(--accent-primary)]/20 border-[var(--accent-primary)] text-[var(--accent-primary)]'
                                : 'bg-[var(--bg-secondary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:border-[var(--text-muted)]'
                                }`}
                        >
                            <Calendar className="w-4 h-4" />
                            <span className="text-sm">
                                {filters.selectedDates.length === 1
                                    ? format(parseISO(filters.selectedDates[0]), 'M月d日', { locale: zhCN })
                                    : filters.selectedDates.length > 1 ? `已选 ${filters.selectedDates.length} 天` : '日期'}
                            </span>
                        </button>

                        {showCalendar && (
                            <DatePickerDropdown
                                groupedDates={groupedDates}
                                selectedDates={draftDates}
                                onSelectDates={handleSelectDates}
                                onClear={handleClearDate}
                            />
                        )}
                    </div>

                    {/* Tags Filter */}
                    <div className="relative">
                        <button
                            onClick={() => setShowTagFilter(!showTagFilter)}
                            className={`flex items-center gap-2 px-3 py-2 rounded-lg border transition-colors ${filters.selectedTags.length > 0
                                ? 'bg-[var(--accent-primary)]/20 border-[var(--accent-primary)] text-[var(--accent-primary)]'
                                : 'bg-[var(--bg-secondary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:border-[var(--text-muted)]'
                                }`}
                        >
                            <Tag className="w-4 h-4" />
                            <span className="text-sm">
                                {filters.selectedTags.length > 0
                                    ? `${filters.selectedTags.length} 个标签`
                                    : '标签'}
                            </span>
                        </button>

                        {showTagFilter && allTags.length > 0 && (
                            <div className="absolute left-1/2 top-full mt-2 min-w-[190px] max-w-[260px] max-h-[26rem] -translate-x-1/2 overflow-y-auto rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-popover)] p-2 shadow-[var(--shadow-card)] backdrop-blur-xl animate-fade-in">
                                <button
                                    onClick={() => {
                                        setSelectedTags([]);
                                        setShowTagFilter(false);
                                    }}
                                    className="mb-1 flex w-full items-center justify-between rounded-xl px-3 py-2 text-left text-sm text-[var(--text-secondary)] transition-colors hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)]"
                                >
                                    <span>清除筛选</span>
                                    {filters.selectedTags.length > 0 && (
                                        <span className="rounded-full bg-[var(--accent-primary)]/15 px-2 py-0.5 text-xs text-[var(--accent-primary)]">
                                            {filters.selectedTags.length}
                                        </span>
                                    )}
                                </button>
                                <div className="my-1 h-px bg-[var(--border-subtle)]" />
                                {allTags.map((tag) => (
                                    <button
                                        key={tag}
                                        onClick={() => {
                                            const newTags = filters.selectedTags.includes(tag)
                                                ? filters.selectedTags.filter((t) => t !== tag)
                                                : [...filters.selectedTags, tag];
                                            setSelectedTags(newTags);
                                        }}
                                        className={`mt-1 flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-sm transition-all ${filters.selectedTags.includes(tag)
                                            ? 'bg-[var(--accent-primary)]/16 text-[var(--accent-primary)] shadow-[inset_0_0_0_1px_rgba(244,63,94,0.22)]'
                                            : 'text-[var(--text-primary)] hover:bg-[var(--bg-card-hover)] hover:text-[var(--text-primary)]'
                                            }`}
                                    >
                                        <span className="truncate">{tag}</span>
                                        {filters.selectedTags.includes(tag) && (
                                            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-primary)] shadow-[0_0_10px_rgba(244,63,94,0.55)]" />
                                        )}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>

                    {/* Favorites */}
                    <button
                        onClick={toggleFavoritesOnly}
                        className={`flex items-center gap-2 px-3 py-2 rounded-lg border transition-colors ${filters.showFavoritesOnly
                            ? 'bg-[var(--accent-primary)]/16 border-[var(--accent-primary)] text-[var(--accent-primary)]'
                            : 'bg-[var(--bg-secondary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:border-[var(--text-muted)]'
                            }`}
                    >
                        <Star className={`w-4 h-4 ${filters.showFavoritesOnly ? 'fill-current' : ''}`} />
                        <span className="text-sm">收藏</span>
                    </button>

                    {/* Import */}
                    <div className="relative">
                        <button
                            onClick={() => {
                                if (backendCapabilities.features.galleryImport) {
                                    setShowImportModal(true);
                                    return;
                                }
                                setShowImportHint((value) => !value);
                            }}
                            className={`flex items-center gap-2 px-3 py-2 rounded-lg border transition-colors ${
                                backendCapabilities.features.galleryImport
                                    ? 'bg-[var(--bg-secondary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--accent-primary)]'
                                    : 'bg-[var(--bg-secondary)] border-[var(--border-subtle)] text-[var(--text-muted)] opacity-70'
                            }`}
                            title={backendCapabilities.features.galleryImport ? '导入到画廊' : '当前后端不支持导入'}
                        >
                            <ImagePlus className="w-4 h-4" />
                            <span className="text-sm">本地导入</span>
                        </button>
                        {showImportHint && !backendCapabilities.features.galleryImport && (
                            <div className="absolute left-1/2 top-full mt-2 w-56 -translate-x-1/2 rounded-lg glass p-3 text-sm text-[var(--text-secondary)] shadow-lg animate-fade-in">
                                当前后端不支持产品内导入。
                            </div>
                        )}
                    </div>

                    {/* Settings */}
                    <SettingsPanel />
                </div>
            </div>

            <AnimatePresence>
                {showImportModal && backendCapabilities.features.galleryImport && (
                    <ImportGalleryModal onClose={() => setShowImportModal(false)} />
                )}
            </AnimatePresence>
        </nav>
    );
}
