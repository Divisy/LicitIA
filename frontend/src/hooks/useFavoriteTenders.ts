import { useCallback, useEffect, useState } from 'react'
import axios from 'axios'
import { getTender, Tender } from '../api/client'
import {
  FAVORITES_CHANGED_EVENT,
  FavoriteTenderRef,
  isFavoriteTender,
  loadFavoriteRefs,
  pullFavoriteRefsFromServer,
  removeFavoriteTender,
  syncFavoritesAfterLogin,
  toggleFavoriteTender,
} from '../utils/favoriteTendersStorage'
import { getSessionEmail } from '../utils/userSession'

export interface UnavailableFavorite {
  ref: FavoriteTenderRef
}

export function useFavoriteTenders() {
  const [refs, setRefs] = useState<FavoriteTenderRef[]>(() => loadFavoriteRefs())
  const [favoriteTenders, setFavoriteTenders] = useState<Tender[]>([])
  const [unavailableFavorites, setUnavailableFavorites] = useState<UnavailableFavorite[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const syncRefs = useCallback(() => {
    setRefs(loadFavoriteRefs())
  }, [])

  const refreshFavoriteTenders = useCallback(async () => {
    const email = getSessionEmail()
    let currentRefs = loadFavoriteRefs()
    if (email) {
      try {
        currentRefs = await pullFavoriteRefsFromServer(email)
      } catch (err) {
        console.error('Failed to load favorites from server', err)
      }
    }
    setRefs(currentRefs)

    if (currentRefs.length === 0) {
      setFavoriteTenders([])
      setUnavailableFavorites([])
      setError(null)
      return
    }

    setLoading(true)
    setError(null)

    const available: Tender[] = []
    const unavailable: UnavailableFavorite[] = []

    await Promise.all(
      currentRefs.map(async (ref) => {
        try {
          const tender = await getTender(ref.tender_id)
          available.push(tender)
        } catch (err) {
          if (axios.isAxiosError(err) && err.response?.status === 404) {
            unavailable.push({ ref })
            return
          }
          console.error('Failed to load favorite tender', ref.tender_id, err)
        }
      })
    )

    const order = new Map(currentRefs.map((ref, index) => [ref.tender_id, index]))
    available.sort(
      (a, b) => (order.get(a.id) ?? 0) - (order.get(b.id) ?? 0)
    )

    setFavoriteTenders(available)
    setUnavailableFavorites(unavailable)
    setLoading(false)
  }, [])

  useEffect(() => {
    const email = getSessionEmail()
    if (!email) {
      syncRefs()
      return
    }
    pullFavoriteRefsFromServer(email)
      .then((items) => setRefs(items))
      .catch((err) => console.error('Failed to sync favorites on load', err))
  }, [syncRefs])

  useEffect(() => {
    const handleChange = () => syncRefs()
    window.addEventListener(FAVORITES_CHANGED_EVENT, handleChange)
    return () => window.removeEventListener(FAVORITES_CHANGED_EVENT, handleChange)
  }, [syncRefs])

  const isFavorite = useCallback(
    (tenderId: string) => isFavoriteTender(tenderId),
    [refs]
  )

  const addFavorite = useCallback(async (tender: Tender) => {
    const { addFavoriteTender } = await import('../utils/favoriteTendersStorage')
    const next = await addFavoriteTender(tender)
    setRefs(next)
    return true
  }, [])

  const removeFavorite = useCallback(async (tenderId: string) => {
    const next = await removeFavoriteTender(tenderId)
    setRefs(next)
    setFavoriteTenders((current) => current.filter((tender) => tender.id !== tenderId))
    setUnavailableFavorites((current) =>
      current.filter((item) => item.ref.tender_id !== tenderId)
    )
  }, [])

  const toggleFavorite = useCallback(async (tender: Tender) => {
    const added = await toggleFavoriteTender(tender)
    setRefs(loadFavoriteRefs())
    return added
  }, [])

  return {
    refs,
    favoriteTenders,
    unavailableFavorites,
    loading,
    error,
    setError,
    isFavorite,
    addFavorite,
    removeFavorite,
    toggleFavorite,
    refreshFavoriteTenders,
    syncRefs,
  }
}