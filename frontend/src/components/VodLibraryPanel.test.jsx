import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithQuery } from '../test/renderWithProviders'

const items = vi.fn()
const categories = vi.fn()

vi.mock('../api', async () => {
  const actual = await vi.importActual('../api')
  return {
    ...actual,
    vodLibraryApi: {
      ...actual.vodLibraryApi,
      items: (...a) => items(...a),
      categories: (...a) => categories(...a),
    },
  }
})

const VodLibraryPanel = (await import('./VodLibraryPanel')).default

const PAGE = {
  ready: true,
  total: 2,
  items: [
    { library_id: 1, stream_id: 101, name: '|EN| The Matrix (1999)', title: 'The Matrix', year: 1999,
      poster_url: '/api/vod/library/poster/1?v=abc', downloaded: true, strm: false },
    { library_id: 2, stream_id: 102, name: 'EN - Heat (1995)', title: 'Heat', year: 1995,
      poster_url: null, downloaded: false, strm: true },
  ],
}

describe('VodLibraryPanel', () => {
  beforeEach(() => {
    items.mockReset().mockResolvedValue(PAGE)
    categories.mockReset().mockResolvedValue([{ category_id: '10', category_name: 'Action', count: 1 }])
  })

  it('shows cleaned titles, local posters, badges and the total', async () => {
    const onSelect = vi.fn()
    renderWithQuery(<VodLibraryPanel accountId="1" kind="movie" noun="movie" onSelect={onSelect} />)
    expect((await screen.findAllByText('Heat')).length).toBeGreaterThan(0)
    expect(screen.getAllByText('The Matrix').length).toBeGreaterThan(0)
    expect(screen.getByText('Downloaded')).toBeInTheDocument()
    expect(screen.getByText('.strm')).toBeInTheDocument()
    expect(screen.getByText('2 movies')).toBeInTheDocument()
    expect(document.querySelector('img').getAttribute('src')).toBe('/api/vod/library/poster/1?v=abc')
    fireEvent.click(screen.getAllByText('Heat')[0])
    expect(onSelect.mock.calls[0][0].stream_id).toBe(102)
  })

  it('searches every category', async () => {
    renderWithQuery(<VodLibraryPanel accountId="1" kind="movie" noun="movie" onSelect={() => {}} />)
    await screen.findAllByText('Heat')
    fireEvent.change(screen.getByLabelText('Search all movies'), { target: { value: 'matrix' } })
    await waitFor(() => expect(items.mock.calls.some((c) => c[2].q === 'matrix')).toBe(true), { timeout: 2000 })
    const call = items.mock.calls.find((c) => c[2].q === 'matrix')
    expect(call[2].categoryId).toBeNull()
  })

  it('explains the one-time build', async () => {
    items.mockResolvedValue({ ready: false, syncing: true, items: [], total: 0 })
    renderWithQuery(<VodLibraryPanel accountId="1" kind="series" noun="show" onSelect={() => {}} />)
    expect(await screen.findByText(/Copying your provider/)).toBeInTheDocument()
  })
})
