import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { Tender } from '../api/client'
import {
  addFavoriteTender,
  getFavoriteStorageKey,
  isFavoriteTender,
  loadFavoriteRefs,
  removeFavoriteTender,
  toggleFavoriteTender,
} from './favoriteTendersStorage'

const sampleTender: Tender = {
  id: '11111111-1111-1111-1111-111111111111',
  external_id: 'CO1.REQ.10000001',
  reference: 'LP-001-2026',
  source: 'secop',
  entity_name: 'Entidad de prueba',
  object_text: 'Objeto de prueba',
  department: 'Cundinamarca',
  municipality: 'Bogotá',
  amount: 1000000,
  publication_date: '2026-01-01T00:00:00.000Z',
  closing_date: '2026-02-01T00:00:00.000Z',
  state: 'Publicado',
  apertura_estado: 'Abierto',
  process_url: 'https://example.com',
  contract_type: 'Interventoría',
  contract_modality: null,
  relevance_score: null,
  is_relevant_interventoria_vial: true,
  documents_extraction_attempted_at: null,
  experience_match_score: null,
  matching_experiences: null,
  created_at: '2026-01-01T00:00:00.000Z',
  updated_at: '2026-01-01T00:00:00.000Z',
}

vi.mock('../api/client', () => ({
  listFavoriteTenders: vi.fn(async () => []),
  mergeFavoriteTenders: vi.fn(async (items: unknown[]) => items),
  addFavoriteTenderApi: vi.fn(async (tender: Tender) => ({
    tender_id: tender.id,
    external_id: tender.external_id,
    reference: tender.reference,
    marked_at: '2026-01-01T00:00:00.000Z',
  })),
  removeFavoriteTenderApi: vi.fn(async () => undefined),
}))

describe('favoriteTendersStorage', () => {
  beforeEach(() => {
    localStorage.clear()
    localStorage.setItem('licitia_user_email', 'usuario@empresa.com')
  })

  it('stores favorites per user email', async () => {
    await addFavoriteTender(sampleTender)

    expect(loadFavoriteRefs()).toHaveLength(1)
    expect(isFavoriteTender(sampleTender.id)).toBe(true)
    expect(getFavoriteStorageKey()).toBe('licitia_favorite_tenders:usuario@empresa.com')
  })

  it('toggles favorite state', async () => {
    expect(await toggleFavoriteTender(sampleTender)).toBe(true)
    expect(isFavoriteTender(sampleTender.id)).toBe(true)

    expect(await toggleFavoriteTender(sampleTender)).toBe(false)
    expect(isFavoriteTender(sampleTender.id)).toBe(false)
  })

  it('removes a favorite by tender id', async () => {
    await addFavoriteTender(sampleTender)
    await removeFavoriteTender(sampleTender.id)

    expect(loadFavoriteRefs()).toHaveLength(0)
  })

  it('dispatches change event when favorites update', async () => {
    const handler = vi.fn()
    window.addEventListener('licitia:favorites-changed', handler)

    await addFavoriteTender(sampleTender)

    expect(handler).toHaveBeenCalledTimes(1)
  })
})