import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithQuery } from '../../test/renderWithProviders'

const updateSettings = vi.fn()
const appUpdate = vi.fn()

vi.mock('../../api', async () => {
  const actual = await vi.importActual('../../api')
  return {
    ...actual,
    vodLibraryApi: {
      getSettings: vi.fn().mockResolvedValue({
        enabled: true, sync_interval_hours: 24, provider_request_seconds: 15,
        fetch_episodes: true, match_tmdb: true, prefetch_posters: true,
      }),
      updateSettings: (...a) => updateSettings(...a),
      status: vi.fn().mockResolvedValue({
        movies: 30000, shows: 8000, shows_with_episodes: 2000, movies_with_details: 0,
        tmdb_pending: 1000, tmdb_matched: 35000, posters_cached: 20000, syncing: false,
        last_sync_at: '2026-12-18T05:00:00Z', last_added: 12, last_removed: 3, last_sync_error: null,
      }),
      sync: vi.fn().mockResolvedValue({ started: true }),
    },
    settingsApi: {
      ...actual.settingsApi,
      get: vi.fn().mockResolvedValue({ tmdb_api_key_set: false }),
      update: (...a) => appUpdate(...a),
      checkPosterArtKey: vi.fn().mockResolvedValue({ ok: true, message: 'The key works.' }),
    },
    accountsApi: { ...actual.accountsApi, list: vi.fn().mockResolvedValue([{ id: 1, name: 'My IPTV', is_active: true }]) },
  }
})

const Section = (await import('./OnDemandLibrarySection')).default

describe('OnDemandLibrarySection', () => {
  beforeEach(() => {
    updateSettings.mockReset().mockImplementation(async (p) => ({ enabled: true, ...p }))
    appUpdate.mockReset().mockResolvedValue({ tmdb_api_key_set: true })
  })

  it('shows progress per account', async () => {
    renderWithQuery(<Section />)
    expect(await screen.findByText('My IPTV')).toBeInTheDocument()
    expect(await screen.findByText(/2,000 of 8,000/)).toBeInTheDocument()
    expect(screen.getByText(/not endorsed or certified by TMDB/)).toBeInTheDocument()
  })

  it('saves a TMDB key through the app settings', async () => {
    renderWithQuery(<Section />)
    fireEvent.change(await screen.findByLabelText('TMDB API key'), { target: { value: ' abc123 ' } })
    fireEvent.click(screen.getByText('Save key'))
    await waitFor(() => expect(appUpdate).toHaveBeenCalledWith({ tmdb_api_key: 'abc123' }))
  })

  it('saves switches immediately', async () => {
    renderWithQuery(<Section />)
    fireEvent.click(await screen.findByLabelText('Save posters in the background'))
    await waitFor(() => expect(updateSettings).toHaveBeenCalledWith({ prefetch_posters: false }))
  })
})
