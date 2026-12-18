import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithQuery } from '../../test/renderWithProviders'

const get = vi.fn()
const update = vi.fn()

vi.mock('../../api', async () => {
  const actual = await vi.importActual('../../api')
  return {
    ...actual,
    arrApi: {
      get: (...a) => get(...a),
      update: (...a) => update(...a),
      regenerateKey: vi.fn(),
      refreshCatalog: vi.fn(),
    },
  }
})

const ArrSection = (await import('./ArrSection')).default

const SETTINGS = {
  enabled: false,
  api_key: 'abc123',
  handoff_subfolder: 'arr',
  handoff_path: '/app/completed/arr',
  quality_label: '1080p',
  source_label: 'WEB-DL',
  quality_options: ['2160p', '1080p', '720p', '480p'],
  source_options: ['WEB-DL', 'WEBRip', 'HDTV', 'BluRay'],
  write_nfo: true,
  catalog_refresh_hours: 12,
  last_catalog_refresh: null,
  last_catalog_error: null,
  tmdb_key_set: false,
  catalog_movies: 10,
  catalog_series: 3,
  torznab_url: 'http://nas:4177/torznab',
  qbt_host: 'nas',
  qbt_port: 4177,
  qbt_url_base: '/qbt',
  jobs: [{ name: 'Show.S01E01.1080p.WEB-DL.x264-MUSTARRD', mode: 'strm', category: 'tv', state: 'completed', created_at: '2026-12-17T10:00:00Z' }],
}

describe('ArrSection', () => {
  beforeEach(() => {
    get.mockReset().mockResolvedValue(SETTINGS)
    update.mockReset().mockImplementation(async (patch) => ({ ...SETTINGS, ...patch }))
  })

  it('shows the values to paste into Prowlarr and Sonarr', async () => {
    renderWithQuery(<ArrSection />)
    expect(await screen.findByText('http://nas:4177/torznab')).toBeInTheDocument()
    expect(screen.getByText('abc123')).toBeInTheDocument()
    expect(screen.getByText('/qbt')).toBeInTheDocument()
    expect(screen.getByText('10 movies')).toBeInTheDocument()
    expect(screen.getByText(/Add a TMDB key/)).toBeInTheDocument()
    expect(screen.getByText('Show.S01E01.1080p.WEB-DL.x264-MUSTARRD')).toBeInTheDocument()
  })

  it('turning the bridge on saves immediately', async () => {
    renderWithQuery(<ArrSection />)
    fireEvent.click(await screen.findByLabelText('Turn on the ARR bridge'))
    await waitFor(() => expect(update).toHaveBeenCalled())
    expect(update.mock.calls[0][0]).toEqual({ enabled: true })
  })
})
