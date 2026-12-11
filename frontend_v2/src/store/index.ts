import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import { useShallow } from 'zustand/react/shallow';
import type { BackendCapabilities, ImageItem, FilterState, UploadedImage, GenerateParams, ThoughtImage } from '../types';
import { getBackendCapabilities, importReferenceImageUrl, loadBackendSettings, loadGallery, loadReferenceImages, resetBackendSettings, saveBackendSettings, saveToGallery, deleteFromGallery, deleteReferenceImage, updateGalleryTags, uploadReferenceImage } from '../services/api';
import type { ReferenceImageAsset } from '../services/api';
import type { AppThemeId } from '../theme/appThemes';
import { normalizeAppThemeId } from '../theme/appThemes';

export type GalleryColumnSize = 5 | 6 | 7;
export type ApiType = string;
export type GalleryDisplayMode = 'waterfall' | 'pagination';

export const DEFAULT_GALLERY_PAGE_SIZE = 60;
export const MIN_GALLERY_PAGE_SIZE = 20;
export const MAX_GALLERY_PAGE_SIZE = 240;
export const DEFAULT_GALLERY_SELECTION_COLOR = '#fdba74';
export const DEFAULT_GALLERY_SELECTION_BOX_COLOR = '#fef08a';
export const DEFAULT_GALLERY_TAG_COLOR = '#f43f5e';

function clampGalleryPageSize(value: number) {
    const parsed = Number.isFinite(value) ? Math.round(value) : DEFAULT_GALLERY_PAGE_SIZE;
    return Math.min(MAX_GALLERY_PAGE_SIZE, Math.max(MIN_GALLERY_PAGE_SIZE, parsed));
}

function applyUiSettings(set: (state: Partial<AppState>) => void, settings: {
    ui?: {
        theme?: AppThemeId;
        prompt?: { autoClear?: boolean };
        gallery?: {
            columns?: number;
            displayMode?: GalleryDisplayMode;
            pageSize?: number;
            deleteLocalFile?: boolean;
            deleteImportedOriginal?: boolean;
            selectionColor?: string;
            selectionBoxColor?: string;
            tagColor?: string;
        };
    };
}) {
    const prompt = settings.ui?.prompt || {};
    const gallery = settings.ui?.gallery || {};
    set({
        appTheme: normalizeAppThemeId(settings.ui?.theme),
        autoClearPrompt: prompt.autoClear ?? false,
        galleryColumns: (gallery.columns || 5) as GalleryColumnSize,
        galleryDisplayMode: gallery.displayMode || 'waterfall',
        galleryPageSize: clampGalleryPageSize(gallery.pageSize ?? DEFAULT_GALLERY_PAGE_SIZE),
        deleteLocalFile: gallery.deleteLocalFile ?? false,
        deleteImportedOriginal: gallery.deleteImportedOriginal ?? false,
        gallerySelectionColor: gallery.selectionColor || DEFAULT_GALLERY_SELECTION_COLOR,
        gallerySelectionBoxColor: gallery.selectionBoxColor || DEFAULT_GALLERY_SELECTION_BOX_COLOR,
        galleryTagColor: gallery.tagColor || DEFAULT_GALLERY_TAG_COLOR,
    });
}

function deriveTags(images: ImageItem[]): string[] {
    const tags = new Set<string>();
    images.forEach((image) => {
        image.tags.forEach((tag) => {
            const cleaned = tag.trim();
            if (cleaned) tags.add(cleaned);
        });
    });
    return Array.from(tags).sort();
}

function deriveTagsAfterDelete(previousTags: string[], remainingImages: ImageItem[], deletedImages: ImageItem[]) {
    const touchedTags = new Set<string>();
    deletedImages.forEach((image) => {
        image.tags.forEach((tag) => {
            const cleaned = tag.trim();
            if (cleaned) touchedTags.add(cleaned);
        });
    });
    if (touchedTags.size === 0) {
        return previousTags;
    }

    const stillUsedTags = new Set<string>();
    remainingImages.forEach((image) => {
        image.tags.forEach((tag) => {
            const cleaned = tag.trim();
            if (touchedTags.has(cleaned)) {
                stillUsedTags.add(cleaned);
            }
        });
    });

    return previousTags.filter((tag) => !touchedTags.has(tag) || stillUsedTags.has(tag));
}

function mergeTags(existing: string[], images: ImageItem[]): string[] {
    const tags = new Set(existing);
    let changed = false;
    images.forEach((image) => {
        image.tags.forEach((tag) => {
            const cleaned = tag.trim();
            if (cleaned && !tags.has(cleaned)) {
                tags.add(cleaned);
                changed = true;
            }
        });
    });
    return changed ? Array.from(tags).sort() : existing;
}

function gallerySortValue(image: ImageItem) {
    const time = new Date(image.createdAt).getTime();
    return Number.isFinite(time) ? time : 0;
}

function galleryResultIndex(image: ImageItem) {
    const raw = (image as ImageItem & { resultIndex?: unknown }).resultIndex;
    const value = Number(raw);
    return Number.isFinite(value) && value > 0 ? value : Number.MAX_SAFE_INTEGER;
}

function sortGalleryImages(images: ImageItem[]) {
    return [...images].sort((a, b) => {
        const byTime = gallerySortValue(b) - gallerySortValue(a);
        if (byTime !== 0) return byTime;
        const byResultIndex = galleryResultIndex(a) - galleryResultIndex(b);
        if (byResultIndex !== 0) return byResultIndex;
        return a.id.localeCompare(b.id);
    });
}

const DEFAULT_PER_API_PARAMS: Record<string, GenerateParams> = {
    openai: {
        ratio: '16:9',
        imageCount: 1,
    },
    cliproxy: {
        cliproxyModel: 'gpt-image-2',
        ratio: '16:9',
        resolution: '2K',
        quality: 'high',
        imageCount: 1,
    },
    nanobanana2: {
        ratio: '16:9',
        quality: 'hd',
        imageCount: 1,
        thinkingLevel: 'High',
    },
    apimart: {
        apimartModel: 'gemini-3-pro-image-preview',
        ratio: '16:9',
        resolution: '4K',
        quality: 'high',
        moderation: 'low',
    },
    sousaku: {
        sousakuModel: 'gpt-image-2',
        ratio: '1:1',
        resolution: '4K',
        sousakuAutoOptimize: true,
        imageCount: 1,
    },
    hotgen: {
        sousakuModel: 'gpt-image-2',
        ratio: '1:1',
        resolution: '4K',
        sousakuAutoOptimize: true,
        imageCount: 1,
    },
    kavilo: {
        model: 'gpt-image-2',
        ratio: '1:1',
        resolution: '2K',
        quality: 'medium',
        imageCount: 1,
    },
    oiioii: {
        model: 'gpt-image-2',
        ratio: '1:1',
        resolution: '2K',
        imageCount: 1,
    },
};

const DEFAULT_SELECTED_MODELS: Record<string, string> = {
    openai: 'gpt-image-2',
    cliproxy: 'gpt-image-2',
    nanobanana2: 'gemini-3.1-flash-image',
    apimart: 'gemini-3-pro-image-preview',
    sousaku: 'gpt-image-2',
    hotgen: 'gpt-image-2',
    kavilo: 'gpt-image-2',
    oiioii: 'gpt-image-2',
};

function pickSharedGenerateParams(params: Partial<GenerateParams>): Partial<GenerateParams> {
    const shared: Partial<GenerateParams> = {};
    if (params.ratio !== undefined) shared.ratio = params.ratio;
    if (params.quality !== undefined) shared.quality = params.quality;
    if (params.size !== undefined) shared.size = params.size;
    if (params.resolution !== undefined) shared.resolution = params.resolution;
    if (params.moderation !== undefined) shared.moderation = params.moderation;
    if (params.imageCount !== undefined) shared.imageCount = params.imageCount;
    if (params.inputMaxEdge !== undefined) shared.inputMaxEdge = params.inputMaxEdge;
    return shared;
}

function canonicalResolution(value: unknown): string | undefined {
    if (typeof value !== 'string') return undefined;
    const normalized = value.trim().toUpperCase();
    return ['1K', '2K', '4K'].includes(normalized) ? normalized : value;
}

function normalizeGenerateParams<T extends Partial<GenerateParams>>(params: T): T {
    if (params.resolution === undefined) return params;
    const resolution = canonicalResolution(params.resolution);
    return resolution === params.resolution ? params : { ...params, resolution } as T;
}

function mergeGenerateParams(
    api: ApiType,
    model: string,
    state: Pick<AppState, 'sharedGenerateParams' | 'perApiParams' | 'perApiModelParams'>,
): GenerateParams {
    return normalizeGenerateParams({
        ...(DEFAULT_PER_API_PARAMS[api] || { ratio: '16:9', quality: 'high', imageCount: 1 }),
        ...(state.perApiParams?.[api] || {}),
        ...(state.perApiModelParams?.[api]?.[model] || {}),
        ...(state.sharedGenerateParams || {}),
    } as GenerateParams);
}

function modelParamKey(api: ApiType): 'apimartModel' | 'cliproxyModel' | 'sousakuModel' | 'model' {
    if (api === 'apimart') return 'apimartModel';
    if (api === 'cliproxy') return 'cliproxyModel';
    if (api === 'sousaku' || api === 'hotgen') return 'sousakuModel';
    return 'model';
}

function buildModelSnapshot(api: ApiType, model: string, base?: Partial<GenerateParams>): GenerateParams {
    const snapshot = normalizeGenerateParams({
        ...(DEFAULT_PER_API_PARAMS[api] || { ratio: '16:9', quality: 'high', imageCount: 1 }),
        ...(base || {}),
    } as GenerateParams);
    if (api === 'apimart') snapshot.apimartModel = model;
    if (api === 'cliproxy') snapshot.cliproxyModel = model;
    if (api === 'sousaku' || api === 'hotgen') snapshot.sousakuModel = model;
    return snapshot;
}

function resolveSelectedModel(api: ApiType, state: Pick<AppState, 'selectedModelByApi' | 'perApiModelParams' | 'perApiParams'>): string {
    const modelKey = modelParamKey(api);
    const currentParams = state.perApiParams?.[api] as Record<string, unknown> | undefined;
    const currentModel = currentParams?.[modelKey];
    return (
        state.selectedModelByApi?.[api] ||
        (typeof currentModel === 'string' ? currentModel : '') ||
        DEFAULT_SELECTED_MODELS[api] || 'gpt-image-2'
    );
}

const GALLERY_LOAD_PAGE_SIZE = 1000;
let galleryLoadVersion = 0;

function mergeGalleryPages(existing: ImageItem[], incoming: ImageItem[]) {
    if (!incoming.length) return existing;
    const byId = new Map(existing.map((image) => [image.id, image]));
    for (const image of incoming) {
        byId.set(image.id, image);
    }
    return sortGalleryImages(Array.from(byId.values()));
}

function libraryImage(ref: ReferenceImageAsset): UploadedImage {
    return {
        id: String(ref.entry_id), entryId: ref.entry_id, refId: ref.ref_id,
        name: ref.name, preview: ref.preview_url || ref.local_url,
        base64: ref.local_url, localUrl: ref.local_url, publicUrl: ref.public_urls?.apimart?.url,
        contentType: ref.content_type, size: ref.size, status: 'ready',
    };
}

function orderedReferences(images: UploadedImage[]) {
    return images.sort((a, b) => (a.entryId ?? Infinity) - (b.entryId ?? Infinity));
}

const pendingReferenceUploads = new Map<string, Promise<string>>();
const pendingReferenceRemovals = new Set<number>();
const referencePageReads = new Set<Set<number>>();

async function uploadLibraryImage(source: File | string): Promise<void> {
    const id = crypto.randomUUID();
    const remote = typeof source === 'string';
    const preview = remote ? source : URL.createObjectURL(source);
    const name = remote ? 'remote-image' : source.name;
    useStore.setState((state) => ({
        uploadedImages: [...state.uploadedImages, { id, name, preview, status: 'uploading' }],
    }));
    const upload = (remote ? importReferenceImageUrl(source) : uploadReferenceImage(source)).then((ref) => {
        const ready = libraryImage(ref);
        useStore.setState((state) => {
            if (!state.uploadedImages.some((img) => img.id === id)) return {};
            const alreadyLoaded = state.uploadedImages.some((img) => img.id === ready.id);
            const others = state.uploadedImages.filter((img) => img.id !== id && img.id !== ready.id);
            return {
                uploadedImages: orderedReferences([...others, ready]),
                selectedReferenceIds: Array.from(new Set([...state.selectedReferenceIds, ready.id])),
                referenceTotal: state.referenceTotal + (alreadyLoaded ? 0 : 1),
            };
        });
        if (!remote) URL.revokeObjectURL(preview);
        return ready.id;
    }).catch((error: unknown) => {
        useStore.setState((state) => ({
            uploadedImages: state.uploadedImages.map((img) => img.id === id ? {
                ...img, status: 'failed', error: error instanceof Error ? error.message : '图片上传失败',
            } : img),
        }));
        return id;
    });
    pendingReferenceUploads.set(id, upload);
    try {
        await upload;
    } finally {
        pendingReferenceUploads.delete(id);
    }
}

interface AppState {
    // Images (loaded from backend JSON)
    images: ImageItem[];
    galleryLoaded: boolean;
    galleryFullyLoaded: boolean;
    backendCapabilities: BackendCapabilities;
    loadBackendCapabilities: () => Promise<void>;
    loadUiSettingsFromServer: () => Promise<void>;
    resetUiSettingsToDefaults: () => Promise<void>;
    loadGalleryFromServer: () => Promise<void>;
    reloadGalleryFromServer: () => Promise<void>;
    addImage: (image: ImageItem) => void;
    addImagesLocal: (images: ImageItem[]) => void;
    addImportedImages: (images: ImageItem[]) => void;
    removeImagesLocal: (ids: string[]) => void;
    addTagsToImagesLocal: (ids: string[], tags: string[]) => void;
    removeTagsFromImagesLocal: (ids: string[], tags: string[]) => void;
    setImagesFavoriteLocal: (ids: string[], favorite: boolean) => void;
    updateImage: (id: string, updates: Partial<ImageItem>) => boolean;
    removeImage: (id: string) => void;
    removeImageLocalOnly: (id: string) => void;
    toggleFavorite: (id: string) => void;
    addTagToImage: (id: string, tag: string) => void;
    removeTagFromImage: (id: string, tag: string) => void;

    // All available tags
    allTags: string[];
    addTag: (tag: string) => void;
    removeTag: (tag: string) => void;

    // Filters
    filters: FilterState;
    setSearchQuery: (query: string) => void;
    setSelectedDates: (dates: string[]) => void;
    setSelectedTags: (tags: string[]) => void;
    toggleFavoritesOnly: () => void;

    // Generation state
    selectedApi: ApiType;
    setSelectedApi: (api: ApiType) => void;
    sharedGenerateParams: Partial<GenerateParams>;
    perApiParams: Record<string, GenerateParams>;
    selectedModelByApi: Record<string, string>;
    perApiModelParams: Record<string, Record<string, GenerateParams>>;
    setSelectedModel: (model: string) => void;
    setGenerateParams: (params: Partial<GenerateParams>) => void;

    // Upload state
    uploadedImages: UploadedImage[];
    selectedReferenceIds: string[];
    referenceCursor: number;
    referenceTotal: number;
    referenceHasMore: boolean;
    addUploadedImage: (image: UploadedImage) => void;
    updateUploadedImage: (id: string, updates: Partial<UploadedImage>) => void;
    removeUploadedImage: (id: string) => Promise<void>;
    clearUploadedImages: () => void;
    loadReferenceImagesFromServer: (options?: { reset?: boolean; limit?: number }) => Promise<void>;
    uploadReferenceImages: (files: File[]) => Promise<void>;
    addReferenceUrl: (url: string) => void;
    setSelectedReferenceIds: (ids: string[]) => void;
    clearSelectedReferenceIds: () => void;
    toggleSelectedReferenceId: (id: string) => void;

    // Mask state (in-memory only, NOT persisted)
    maskData: Record<string, string>;      // imageId -> mask PNG dataURL
    maskFeather: Record<string, number>;   // imageId -> feather radius
    setMaskData: (imageId: string, dataUrl: string, feather?: number) => void;
    removeMaskData: (imageId: string) => void;
    clearMaskData: () => void;

    // UI state
    isGenerating: boolean;
    setIsGenerating: (value: boolean) => void;
    currentPrompt: string;
    setCurrentPrompt: (prompt: string) => void;
    autoClearPrompt: boolean;
    setAutoClearPrompt: (value: boolean) => void;
    appTheme: AppThemeId;
    setAppTheme: (theme: AppThemeId) => void;

    // Gallery modal state
    selectedImage: ImageItem | null;
    setSelectedImage: (image: ImageItem | null) => void;
    selectedImageIds: string[];
    setSelectedImageIds: (ids: string[]) => void;
    clearSelectedImageIds: () => void;
    toggleSelectedImageId: (id: string) => void;

    // Gallery settings
    galleryColumns: GalleryColumnSize;
    setGalleryColumns: (cols: GalleryColumnSize) => void;
    galleryDisplayMode: GalleryDisplayMode;
    setGalleryDisplayMode: (mode: GalleryDisplayMode) => void;
    galleryPageSize: number;
    setGalleryPageSize: (value: number) => void;
    deleteLocalFile: boolean;
    setDeleteLocalFile: (value: boolean) => void;
    deleteImportedOriginal: boolean;
    setDeleteImportedOriginal: (value: boolean) => void;
    gallerySelectionColor: string;
    setGallerySelectionColor: (value: string) => void;
    gallerySelectionBoxColor: string;
    setGallerySelectionBoxColor: (value: string) => void;
    galleryTagColor: string;
    setGalleryTagColor: (value: string) => void;

    // Thought images (draft images from Nanobanana2 thinking)
    thoughtImages: ThoughtImage[];
    addThoughtImages: (images: ThoughtImage[]) => void;
    removeThoughtImage: (id: string) => void;
    clearThoughtImages: () => void;
}

export const useStore = create<AppState>()(
    persist(
        (set, get) => ({
            // Images - loaded from backend JSON, NOT persisted to localStorage
            images: [],
            galleryLoaded: false,
            galleryFullyLoaded: false,
            backendCapabilities: {
                backendVersion: 'v1',
                features: {
                    galleryImport: false,
                },
            },

            loadBackendCapabilities: async () => {
                const capabilities = await getBackendCapabilities();
                set({ backendCapabilities: capabilities });
            },

            loadUiSettingsFromServer: async () => {
                try {
                    const settings = await loadBackendSettings();
                    applyUiSettings(set, {
                        ui: {
                            prompt: {
                                autoClear: settings.ui.prompt.autoClear.value,
                            },
                            theme: settings.ui.theme?.value,
                            gallery: {
                                columns: settings.ui.gallery.columns.value,
                                displayMode: settings.ui.gallery.displayMode.value,
                                pageSize: settings.ui.gallery.pageSize.value,
                                deleteLocalFile: settings.ui.gallery.deleteLocalFile.value,
                                deleteImportedOriginal: settings.ui.gallery.deleteImportedOriginal.value,
                                selectionColor: settings.ui.gallery.selectionColor.value,
                                selectionBoxColor: settings.ui.gallery.selectionBoxColor.value,
                                tagColor: settings.ui.gallery.tagColor.value,
                            },
                        },
                    });
                } catch (error) {
                    console.warn('Failed to load UI settings from server:', error);
                }
            },

            resetUiSettingsToDefaults: async () => {
                const settings = await resetBackendSettings();
                applyUiSettings(set, settings);
            },

            loadGalleryFromServer: async () => {
                if (galleryLoadVersion !== 0) return;
                await get().reloadGalleryFromServer();
            },

            reloadGalleryFromServer: async () => {
                const action = galleryLoadVersion === 0 ? 'Loaded' : 'Reloaded';
                const version = ++galleryLoadVersion;
                set({ galleryFullyLoaded: false });
                try {
                    const firstPage = await loadGallery({ limit: GALLERY_LOAD_PAGE_SIZE, offset: 0 });
                    if (version !== galleryLoadVersion) return;
                    const firstImages = sortGalleryImages(firstPage.images);
                    set({ images: firstImages, allTags: deriveTags(firstImages), galleryLoaded: true });
                    console.log(`📦 ${action} ${firstImages.length} gallery images from server`);

                    let offset = firstPage.images.length;
                    while (firstPage.images.length === GALLERY_LOAD_PAGE_SIZE) {
                        const page = await loadGallery({ limit: GALLERY_LOAD_PAGE_SIZE, offset });
                        if (version !== galleryLoadVersion) return;
                        if (!page.images.length) break;
                        const merged = mergeGalleryPages(get().images, page.images);
                        set({ images: merged, allTags: deriveTags(merged) });
                        offset += page.images.length;
                        console.log(`📦 ${action} ${offset} gallery images from server`);
                        if (page.images.length < GALLERY_LOAD_PAGE_SIZE) break;
                    }
                    set({ galleryFullyLoaded: true });
                } catch (e) {
                    if (version !== galleryLoadVersion) return;
                    console.warn('Failed to load gallery from server:', e);
                    set({ galleryLoaded: true });
                }
            },

            addImage: (image) => {
                set((state) => {
                    const images = [image, ...state.images];
                    return { images, allTags: mergeTags(state.allTags, [image]) };
                });
                // Only save to backend if not a loading placeholder
                if (image.status === 'success') {
                    saveToGallery(image).catch(e => console.error('Failed to save image:', e));
                }
            },

            addImagesLocal: (nextImages) => {
                if (nextImages.length === 0) return;
                set((state) => ({
                    images: [...nextImages, ...state.images],
                    allTags: mergeTags(state.allTags, nextImages),
                }));
            },

            addImportedImages: (images) => {
                set((state) => {
                    const existingIds = new Set(state.images.map((img) => img.id));
                    const nextImages = images.filter((img) => !existingIds.has(img.id));
                    const mergedImages = [...nextImages, ...state.images];
                    return {
                        images: mergedImages,
                        allTags: mergeTags(state.allTags, nextImages),
                    };
                });
            },

            removeImagesLocal: (ids) => set((state) => {
                const idSet = new Set(ids);
                const deletedImages = state.images.filter((image) => idSet.has(image.id));
                const images = state.images.filter((image) => !idSet.has(image.id));
                const allTags = deriveTagsAfterDelete(state.allTags, images, deletedImages);
                return {
                    images,
                    allTags,
                    selectedImageIds: state.selectedImageIds.filter((id) => !idSet.has(id)),
                    filters: {
                        ...state.filters,
                        selectedTags: state.filters.selectedTags.filter((tag) => allTags.includes(tag)),
                    },
                };
            }),

            addTagsToImagesLocal: (ids, tags) => set((state) => {
                const idSet = new Set(ids);
                const cleaned = tags.map((tag) => tag.trim()).filter(Boolean);
                const images = state.images.map((image) => {
                    if (!idSet.has(image.id)) return image;
                    return { ...image, tags: Array.from(new Set([...image.tags, ...cleaned])) };
                });
                return { images, allTags: deriveTags(images) };
            }),

            removeTagsFromImagesLocal: (ids, tags) => set((state) => {
                const idSet = new Set(ids);
                const removeSet = new Set(tags.map((tag) => tag.trim()).filter(Boolean));
                const images = state.images.map((image) => {
                    if (!idSet.has(image.id)) return image;
                    return { ...image, tags: image.tags.filter((tag) => !removeSet.has(tag)) };
                });
                const allTags = deriveTags(images);
                return {
                    images,
                    allTags,
                    filters: {
                        ...state.filters,
                        selectedTags: state.filters.selectedTags.filter((tag) => allTags.includes(tag)),
                    },
                };
            }),

            setImagesFavoriteLocal: (ids, favorite) => set((state) => {
                const idSet = new Set(ids);
                return {
                    images: state.images.map((image) => (
                        idSet.has(image.id) ? { ...image, isFavorite: favorite } : image
                    )),
                };
            }),

            updateImage: (id, updates) => {
                console.log(`📝 updateImage called for ${id}`, updates);
                let applied = false;
                set((state) => {
                    if (!state.images.some((img) => img.id === id)) {
                        return state;
                    }
                    applied = true;
                    const images = state.images.map((img) =>
                        img.id === id ? { ...img, ...updates } : img
                    );
                    const allTags = Array.isArray(updates.tags) ? deriveTags(images) : state.allTags;
                    return {
                        images,
                        allTags,
                        filters: Array.isArray(updates.tags)
                            ? {
                                ...state.filters,
                                selectedTags: state.filters.selectedTags.filter((tag) => allTags.includes(tag)),
                            }
                            : state.filters,
                    };
                });
                if (!applied) {
                    return false;
                }
                // Save to backend if updated to success status
                const updated = get().images.find(img => img.id === id);
                if (updated && updated.status === 'success') {
                    console.log(`💾 Saving to gallery: ${id}`);
                    saveToGallery(updated).catch(e => console.error('Failed to update image:', e));
                }
                return true;
            },

            removeImage: (id) => {
                // Check if image was saved to backend before deleting
                const image = get().images.find(img => img.id === id);
                const wasSaved = image?.status === 'success';
                const shouldDeleteLocal = get().deleteLocalFile;

                console.log(`🗑️ removeImage called for ${id}, wasSaved=${wasSaved}, deleteLocal=${shouldDeleteLocal}`);
                set((state) => {
                    const deletedImages = state.images.filter((img) => img.id === id);
                    const images = state.images.filter((img) => img.id !== id);
                    const allTags = deriveTagsAfterDelete(state.allTags, images, deletedImages);
                    return {
                        images,
                        allTags,
                        filters: {
                            ...state.filters,
                            selectedTags: state.filters.selectedTags.filter((tag) =>
                                allTags.includes(tag)
                            ),
                        },
                    };
                });

                if (wasSaved) {
                    deleteFromGallery(id, shouldDeleteLocal).catch(e => console.error('Failed to delete image:', e));
                }
            },

            removeImageLocalOnly: (id) => {
                set((state) => {
                    const deletedImages = state.images.filter((img) => img.id === id);
                    const images = state.images.filter((img) => img.id !== id);
                    const allTags = deriveTagsAfterDelete(state.allTags, images, deletedImages);
                    return {
                        images,
                        allTags,
                        selectedImageIds: state.selectedImageIds.filter((item) => item !== id),
                        filters: {
                            ...state.filters,
                            selectedTags: state.filters.selectedTags.filter((tag) =>
                                allTags.includes(tag)
                            ),
                        },
                    };
                });
            },

            toggleFavorite: (id) => {
                const state = get();
                const updatedImages = state.images.map((img) =>
                    img.id === id ? { ...img, isFavorite: !img.isFavorite } : img
                );
                set({ images: updatedImages });
                // Save updated image to backend
                const updated = updatedImages.find(img => img.id === id);
                if (updated) saveToGallery(updated).catch(e => console.error('Failed to update image:', e));
            },

            addTagToImage: (id, tag) => {
                const state = get();
                const updatedImages = state.images.map((img) =>
                    img.id === id && !img.tags.includes(tag)
                        ? { ...img, tags: [...img.tags, tag] }
                        : img
                );
                set({ images: updatedImages, allTags: deriveTags(updatedImages) });
                const updated = updatedImages.find(img => img.id === id);
                if (updated) saveToGallery(updated).catch(e => console.error('Failed to update image:', e));
            },

            removeTagFromImage: (id, tag) => {
                const state = get();
                const updatedImages = state.images.map((img) =>
                    img.id === id ? { ...img, tags: img.tags.filter((t) => t !== tag) } : img
                );
                const allTags = deriveTags(updatedImages);
                set((state) => ({
                    images: updatedImages,
                    allTags,
                    filters: {
                        ...state.filters,
                        selectedTags: state.filters.selectedTags.filter((selected) => allTags.includes(selected)),
                    },
                }));
                const updated = updatedImages.find(img => img.id === id);
                if (updated) saveToGallery(updated).catch(e => console.error('Failed to update image:', e));

                // Auto-remove from global tags if no image uses this tag anymore
                const stillInUse = updatedImages.some(img => img.tags.includes(tag));
                if (!stillInUse) {
                    get().removeTag(tag);
                }
            },

            // Tags
            allTags: [],
            addTag: (tag) => {
                set((state) => ({
                    allTags: state.allTags.includes(tag) ? state.allTags : [...state.allTags, tag]
                }));
                updateGalleryTags(get().allTags).catch(e => console.error('Failed to update tags:', e));
            },
            removeTag: (tag) => {
                set((state) => ({ allTags: state.allTags.filter((t) => t !== tag) }));
                updateGalleryTags(get().allTags).catch(e => console.error('Failed to update tags:', e));
            },

            // Filters (NOT persisted)
            filters: {
                searchQuery: '',
                selectedDates: [],
                selectedTags: [],
                showFavoritesOnly: false,
            },
            setSearchQuery: (query) => set((state) => ({
                filters: { ...state.filters, searchQuery: query }
            })),
            setSelectedDates: (dates) => set((state) => {
                const selectedDates = [...new Set(dates)].sort();
                if (selectedDates.length === state.filters.selectedDates.length
                    && selectedDates.every((date, index) => date === state.filters.selectedDates[index])) {
                    return state;
                }
                return { filters: { ...state.filters, selectedDates } };
            }),
            setSelectedTags: (tags) => set((state) => ({
                filters: { ...state.filters, selectedTags: tags }
            })),
            toggleFavoritesOnly: () => set((state) => ({
                filters: { ...state.filters, showFavoritesOnly: !state.filters.showFavoritesOnly }
            })),

            // Generation - each API has its own default params
            selectedApi: 'openai',
            setSelectedApi: (api) => set(() => ({
                selectedApi: api,
            })),
            // Shared user preferences that should survive API/model switches.
            sharedGenerateParams: {},
            perApiParams: DEFAULT_PER_API_PARAMS,
            selectedModelByApi: DEFAULT_SELECTED_MODELS,
            perApiModelParams: {
                openai: {
                    [DEFAULT_SELECTED_MODELS.openai]: buildModelSnapshot('openai', DEFAULT_SELECTED_MODELS.openai),
                },
                cliproxy: {
                    [DEFAULT_SELECTED_MODELS.cliproxy]: buildModelSnapshot('cliproxy', DEFAULT_SELECTED_MODELS.cliproxy),
                },
                nanobanana2: {
                    [DEFAULT_SELECTED_MODELS.nanobanana2]: buildModelSnapshot('nanobanana2', DEFAULT_SELECTED_MODELS.nanobanana2),
                },
                apimart: {
                    [DEFAULT_SELECTED_MODELS.apimart]: buildModelSnapshot('apimart', DEFAULT_SELECTED_MODELS.apimart),
                },
                sousaku: {
                    [DEFAULT_SELECTED_MODELS.sousaku]: buildModelSnapshot('sousaku', DEFAULT_SELECTED_MODELS.sousaku),
                },
                hotgen: {
                    [DEFAULT_SELECTED_MODELS.hotgen]: buildModelSnapshot('hotgen', DEFAULT_SELECTED_MODELS.hotgen),
                },
            },
            setSelectedModel: (model) => set((state) => {
                const api = state.selectedApi;
                const currentModels = state.perApiModelParams?.[api] || {};
                const nextSnapshot = currentModels[model] || buildModelSnapshot(api, model, mergeGenerateParams(api, model, state));
                const nextPerApiModelParams = {
                    ...state.perApiModelParams,
                    [api]: {
                        ...currentModels,
                        [model]: nextSnapshot,
                    },
                };
                const nextPerApiParams = {
                    ...state.perApiParams,
                    [api]: nextSnapshot,
                };
                return {
                    selectedModelByApi: {
                        ...state.selectedModelByApi,
                        [api]: model,
                    },
                    perApiModelParams: nextPerApiModelParams,
                    perApiParams: nextPerApiParams,
                };
            }),
            // generateParams is computed via selector: useGenerateParams()
            setGenerateParams: (params) => set((state) => {
                const nextParams = normalizeGenerateParams(params);
                return {
                // Keep common knobs globally stable, but still remember the current model snapshot.
                sharedGenerateParams: {
                    ...state.sharedGenerateParams,
                    ...pickSharedGenerateParams(nextParams),
                },
                perApiModelParams: (() => {
                    const api = state.selectedApi;
                    const model = resolveSelectedModel(api, state);
                    const currentModels = state.perApiModelParams?.[api] || {};
                    const baseSnapshot = currentModels[model] || buildModelSnapshot(api, model, state.perApiParams?.[api]);
                    const nextSnapshot = normalizeGenerateParams({
                        ...baseSnapshot,
                        ...nextParams,
                    });
                    if (api === 'apimart') nextSnapshot.apimartModel = model;
                    if (api === 'cliproxy') nextSnapshot.cliproxyModel = model;
                    if (api === 'sousaku' || api === 'hotgen') nextSnapshot.sousakuModel = model;
                    return {
                        ...state.perApiModelParams,
                        [api]: {
                            ...currentModels,
                            [model]: nextSnapshot,
                        },
                    };
                })(),
                perApiParams: (() => {
                    const api = state.selectedApi;
                    const model = resolveSelectedModel(api, state);
                    const currentModels = state.perApiModelParams?.[api] || {};
                    const baseSnapshot = currentModels[model] || buildModelSnapshot(api, model, state.perApiParams?.[api]);
                    const nextSnapshot = normalizeGenerateParams({
                        ...baseSnapshot,
                        ...nextParams,
                    });
                    if (api === 'apimart') nextSnapshot.apimartModel = model;
                    if (api === 'cliproxy') nextSnapshot.cliproxyModel = model;
                    if (api === 'sousaku' || api === 'hotgen') nextSnapshot.sousakuModel = model;
                    return {
                        ...state.perApiParams,
                        [api]: nextSnapshot,
                    };
                })(),
                };
            }),

            // Reference entries are stored in the backend library.
            uploadedImages: [],
            selectedReferenceIds: [],
            referenceCursor: 0,
            referenceTotal: 0,
            referenceHasMore: false,
            addUploadedImage: (image) => set((state) => ({
                uploadedImages: [...state.uploadedImages, image]
            })),
            updateUploadedImage: (id, updates) => set((state) => ({
                uploadedImages: state.uploadedImages.map((img) => (
                    img.id === id ? { ...img, ...updates } : img
                )),
            })),
            removeUploadedImage: async (id) => {
                const pending = pendingReferenceUploads.get(id);
                const target = pending ? await pending : id;
                const snapshot = get();
                const image = snapshot.uploadedImages.find((img) => img.id === target);
                if (!image) return;
                const entryId = image.entryId;
                if (entryId !== undefined) pendingReferenceRemovals.add(entryId);
                set((state) => ({
                    uploadedImages: state.uploadedImages.filter((img) => img.id !== target),
                    selectedReferenceIds: state.selectedReferenceIds.filter((item) => item !== target),
                }));

                try {
                    if (image.refId && entryId !== undefined) {
                        await deleteReferenceImage(image.refId, entryId);
                        for (const removed of referencePageReads) removed.add(entryId);
                    }
                } catch (error) {
                    set((state) => {
                        const selected = state.selectedReferenceIds.slice();
                        const previousIndex = snapshot.selectedReferenceIds.indexOf(target);
                        if (previousIndex >= 0) {
                            const following = snapshot.selectedReferenceIds.slice(previousIndex + 1);
                            const nextIndex = selected.findIndex((item) => following.includes(item));
                            selected.splice(nextIndex < 0 ? selected.length : nextIndex, 0, target);
                        }
                        return {
                            uploadedImages: orderedReferences([...state.uploadedImages, image]),
                            selectedReferenceIds: selected,
                        };
                    });
                    throw error;
                } finally {
                    if (entryId !== undefined) pendingReferenceRemovals.delete(entryId);
                }

                set((state) => {
                    const { [target]: _m, ...restMask } = state.maskData;
                    const { [target]: _f, ...restFeather } = state.maskFeather;
                    return {
                        referenceTotal: Math.max(0, state.referenceTotal - (entryId === undefined ? 0 : 1)),
                        maskData: restMask, maskFeather: restFeather,
                    };
                });
                if (image.preview.startsWith('blob:')) URL.revokeObjectURL(image.preview);
            },
            clearUploadedImages: () => set({
                uploadedImages: [], selectedReferenceIds: [], maskData: {}, maskFeather: {},
                referenceCursor: 0, referenceTotal: 0, referenceHasMore: false,
            }),
            loadReferenceImagesFromServer: async (options = {}) => {
                const removed = new Set<number>();
                referencePageReads.add(removed);
                try {
                    const before = options.reset ? undefined : get().referenceCursor || undefined;
                    const { items, total, hasMore } = await loadReferenceImages(options.limit ?? 120, before);
                    set((state) => {
                        const images = new Map(state.uploadedImages.map((img) => [img.id, img]));
                        for (const ref of items) {
                            if (removed.has(ref.entry_id) || pendingReferenceRemovals.has(ref.entry_id)) continue;
                            const img = libraryImage(ref);
                            images.set(img.id, img);
                        }
                        const cursor = items.at(-1)?.entry_id ?? before ?? 0;
                        const olderPage = !state.referenceCursor || cursor <= state.referenceCursor;
                        return {
                            uploadedImages: orderedReferences(Array.from(images.values())),
                            referenceCursor: olderPage ? cursor : state.referenceCursor,
                            referenceHasMore: olderPage ? hasMore : state.referenceHasMore,
                            referenceTotal: total,
                        };
                    });
                } finally {
                    referencePageReads.delete(removed);
                }
            },
            uploadReferenceImages: async (files) => {
                for (const file of files.filter((item) => item.type.startsWith('image/'))) {
                    await uploadLibraryImage(file);
                }
            },
            addReferenceUrl: (url) => { void uploadLibraryImage(url); },
            setSelectedReferenceIds: (ids) => set((state) => {
                const readyIds = new Set(
                    state.uploadedImages
                        .filter((img) => Boolean(img.refId || img.localUrl || img.publicUrl || img.base64) && (img.status || 'ready') === 'ready')
                        .map((img) => img.id),
                );
                return { selectedReferenceIds: Array.from(new Set(ids.filter((id) => readyIds.has(id)))) };
            }),
            clearSelectedReferenceIds: () => set({ selectedReferenceIds: [] }),
            toggleSelectedReferenceId: (id) => set((state) => {
                const image = state.uploadedImages.find((img) => img.id === id);
                if (!image || !Boolean(image.refId || image.localUrl || image.publicUrl || image.base64) || (image.status || 'ready') !== 'ready') {
                    return {};
                }
                const exists = state.selectedReferenceIds.includes(id);
                return {
                    selectedReferenceIds: exists
                        ? state.selectedReferenceIds.filter((item) => item !== id)
                        : [...state.selectedReferenceIds, id],
                };
            }),

            // Mask data (NOT persisted — lives only in memory)
            maskData: {},
            maskFeather: {},
            setMaskData: (imageId, dataUrl, feather) => set((state) => ({
                maskData: { ...state.maskData, [imageId]: dataUrl },
                maskFeather: { ...state.maskFeather, [imageId]: feather ?? 0 },
            })),
            removeMaskData: (imageId) => set((state) => {
                const { [imageId]: _m, ...restMask } = state.maskData;
                const { [imageId]: _f, ...restFeather } = state.maskFeather;
                return { maskData: restMask, maskFeather: restFeather };
            }),
            clearMaskData: () => set({ maskData: {}, maskFeather: {} }),

            // UI
            isGenerating: false,
            setIsGenerating: (value) => set({ isGenerating: value }),
            currentPrompt: '',
            setCurrentPrompt: (prompt) => set({ currentPrompt: prompt }),
            autoClearPrompt: false,
            setAutoClearPrompt: (value) => {
                set({ autoClearPrompt: value });
                saveBackendSettings({ ui: { prompt: { autoClear: value } } }).catch(e => console.error('Failed to save setting:', e));
            },
            appTheme: 'default',
            setAppTheme: (theme) => {
                const nextTheme = normalizeAppThemeId(theme);
                set({ appTheme: nextTheme });
                saveBackendSettings({ ui: { theme: nextTheme } }).catch(e => console.error('Failed to save setting:', e));
            },

            // Gallery modal
            selectedImage: null,
            setSelectedImage: (image) => set({ selectedImage: image }),
            selectedImageIds: [],
            setSelectedImageIds: (ids) => set({ selectedImageIds: Array.from(new Set(ids)) }),
            clearSelectedImageIds: () => set({ selectedImageIds: [] }),
            toggleSelectedImageId: (id) => set((state) => {
                const exists = state.selectedImageIds.includes(id);
                return {
                    selectedImageIds: exists
                        ? state.selectedImageIds.filter((item) => item !== id)
                        : [...state.selectedImageIds, id],
                };
            }),

            // Gallery settings
            galleryColumns: 5,
            setGalleryColumns: (cols) => {
                set({ galleryColumns: cols });
                saveBackendSettings({ ui: { gallery: { columns: cols } } }).catch(e => console.error('Failed to save setting:', e));
            },
            galleryDisplayMode: 'waterfall',
            setGalleryDisplayMode: (mode) => {
                set({ galleryDisplayMode: mode });
                saveBackendSettings({ ui: { gallery: { displayMode: mode } } }).catch(e => console.error('Failed to save setting:', e));
            },
            galleryPageSize: DEFAULT_GALLERY_PAGE_SIZE,
            setGalleryPageSize: (value) => {
                const nextValue = clampGalleryPageSize(value);
                set({ galleryPageSize: nextValue });
                saveBackendSettings({ ui: { gallery: { pageSize: nextValue } } }).catch(e => console.error('Failed to save setting:', e));
            },
            deleteLocalFile: false,
            setDeleteLocalFile: (value) => {
                set({ deleteLocalFile: value });
                saveBackendSettings({ ui: { gallery: { deleteLocalFile: value } } }).catch(e => console.error('Failed to save setting:', e));
            },
            deleteImportedOriginal: false,
            setDeleteImportedOriginal: (value) => {
                set({ deleteImportedOriginal: value });
                saveBackendSettings({ ui: { gallery: { deleteImportedOriginal: value } } }).catch(e => console.error('Failed to save setting:', e));
            },
            gallerySelectionColor: DEFAULT_GALLERY_SELECTION_COLOR,
            setGallerySelectionColor: (value) => {
                set({ gallerySelectionColor: value });
                saveBackendSettings({ ui: { gallery: { selectionColor: value } } }).catch(e => console.error('Failed to save setting:', e));
            },
            gallerySelectionBoxColor: DEFAULT_GALLERY_SELECTION_BOX_COLOR,
            setGallerySelectionBoxColor: (value) => {
                set({ gallerySelectionBoxColor: value });
                saveBackendSettings({ ui: { gallery: { selectionBoxColor: value } } }).catch(e => console.error('Failed to save setting:', e));
            },
            galleryTagColor: DEFAULT_GALLERY_TAG_COLOR,
            setGalleryTagColor: (value) => {
                set({ galleryTagColor: value });
                saveBackendSettings({ ui: { gallery: { tagColor: value } } }).catch(e => console.error('Failed to save setting:', e));
            },

            // Thought images (NOT persisted)
            thoughtImages: [],
            addThoughtImages: (images) => set((state) => ({
                thoughtImages: [...state.thoughtImages, ...images]
            })),
            removeThoughtImage: (id) => set((state) => ({
                thoughtImages: state.thoughtImages.filter((img) => img.id !== id)
            })),
            clearThoughtImages: () => set({ thoughtImages: [] }),
        }),
        {
            name: 'apimart-v2-storage',
            // Only persist settings, NOT images (they're in backend JSON now)
            partialize: (state) => ({
                selectedApi: state.selectedApi,
                sharedGenerateParams: state.sharedGenerateParams,
                perApiParams: state.perApiParams,
                selectedModelByApi: state.selectedModelByApi,
                perApiModelParams: state.perApiModelParams,
            }),
        }
    )
);

// Selector hook: returns generateParams for the currently selected API
export const useGenerateParams = () =>
    useStore(useShallow((s) => {
        const api = s.selectedApi;
        const model = resolveSelectedModel(api, s);
        // Shared params stay consistent across API/model switches; model snapshot fills provider-specific fields.
        return mergeGenerateParams(api, model, s);
    }));
