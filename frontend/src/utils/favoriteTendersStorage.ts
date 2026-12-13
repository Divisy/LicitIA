import type { Tender } from '../api/client'
import {
  addFavoriteTenderApi,
  listFavoriteTenders,
  mergeFavoriteTenders,
  removeFavoriteTenderApi,
  type FavoriteTenderRef as ApiFavoriteRef,
} from '../api/client'
import { getSessionEmail } from './userSession'

export const FAVORITES_CHANGED_EVENT = 'licitia:favorites-changed'

export interface FavoriteTenderRef {
  tender_id: string
  external_id: string
  reference?: string | null
  marked_at: string
}

export function getUserEmail(): string {
  return getSessionEmail()
}

export function getFavoriteStorageKey(email?: string): string {
  const resolved = (email || getUserEmail()).trim().toLowerCase()
  return `licitia_favorite_tenders:${resolved || 'anonymous'}`
}

export function loadFavoriteRefs(email?: string): FavoriteTenderRef[] {
  const raw = localStorage.getItem(getFavoriteStorageKey(email))
  if (!raw) {
    return []
  }
  try {
    const parsed = JSON.parse(raw) as FavoriteTenderRef[]
    if (!Array.isArray(parsed)) {
      return []
    }
    return parsed.filter((item) => Boolean(item?.tender_id))
  } catch {
    return []
  }
}

export function saveFavoriteRefs(refs: FavoriteTenderRef[], email?: string): void {
  localStorage.setItem(getFavoriteStorageKey(email), JSON.stringify(refs))
  window.dispatchEvent(new CustomEvent(FAVORITES_CHANGED_EVENT))
}

function toCacheRefs(items: ApiFavoriteRef[]): FavoriteTenderRef[] {
  return items.map((item) => ({
    tender_id: item.tender_id,
    external_id: item.external_id,
    reference: item.reference,
    marked_at: item.marked_at,
  }))
}

export async function pullFavoriteRefsFromServer(email?: string): Promise<FavoriteTenderRef[]> {
  const resolved = (email || getUserEmail()).trim().toLowerCase()
  if (!resolved) {
    return loadFavoriteRefs()
  }
  const items = await listFavoriteTenders(resolved)
  const refs = toCacheRefs(items)
  saveFavoriteRefs(refs, resolved)
  return refs
}

/** Merge browser-only favorites into the server list, then refresh the cache. */
export async function syncFavoritesAfterLogin(email?: string): Promise<FavoriteTenderRef[]> {
  const resolved = (email || getUserEmail()).trim().toLowerCase()
  if (!resolved) {
    return []
  }
  const local = loadFavoriteRefs(resolved)
  if (local.length > 0) {
    const merged = await mergeFavoriteTenders(local, resolved)
    saveFavoriteRefs(toCacheRefs(merged), resolved)
    return toCacheRefs(merged)
  }
  return pullFavoriteRefsFromServer(resolved)
}

export function isFavoriteTender(tenderId: string, email?: string): boolean {
  return loadFavoriteRefs(email).some((ref) => ref.tender_id === tenderId)
}

export async function addFavoriteTender(
  tender: Tender,
  email?: string
): Promise<FavoriteTenderRef[]> {
  const resolved = (email || getUserEmail()).trim().toLowerCase()
  if (resolved) {
    const created = await addFavoriteTenderApi(tender)
    const refs = loadFavoriteRefs(resolved)
    const next = [
      {
        tender_id: created.tender_id,
        external_id: created.external_id,
        reference: created.reference,
        marked_at: created.marked_at,
      },
      ...refs.filter((ref) => ref.tender_id !== tender.id),
    ]
    saveFavoriteRefs(next, resolved)
    return next
  }
  const refs = loadFavoriteRefs(resolved)
  if (refs.some((ref) => ref.tender_id === tender.id)) {
    return refs
  }
  const next: FavoriteTenderRef[] = [
    {
      tender_id: tender.id,
      external_id: tender.external_id,
      reference: tender.reference,
      marked_at: new Date().toISOString(),
    },
    ...refs,
  ]
  saveFavoriteRefs(next, resolved)
  return next
}

export async function removeFavoriteTender(
  tenderId: string,
  email?: string
): Promise<FavoriteTenderRef[]> {
  const resolved = (email || getUserEmail()).trim().toLowerCase()
  if (resolved) {
    try {
      await removeFavoriteTenderApi(tenderId)
    } catch (err) {
      const status = (err as { response?: { status?: number } })?.response?.status
      if (status !== 404) {
        throw err
      }
    }
  }
  const next = loadFavoriteRefs(resolved).filter((ref) => ref.tender_id !== tenderId)
  saveFavoriteRefs(next, resolved)
  return next
}

export async function toggleFavoriteTender(
  tender: Tender,
  email?: string
): Promise<boolean> {
  if (isFavoriteTender(tender.id, email)) {
    await removeFavoriteTender(tender.id, email)
    return false
  }
  await addFavoriteTender(tender, email)
  return true
}