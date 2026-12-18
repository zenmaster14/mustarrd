import { describe, expect, it, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithQuery } from '../test/renderWithProviders'

const downloadMovie = vi.fn()
const downloadSeries = vi.fn()

vi.mock('../api', async () => {
  const actual = await vi.importActual('../api')
  return {
    ...actual,
    vodApi: {
      ...actual.vodApi,
      getMovieInfo: () => Promise.resolve({ info: { releasedate: '1999-03-31' } }),
      getSeriesInfo: () =>
        Promise.resolve({
          episodes: { 1: [{ id: 'e1', episode_num: 1, season: 1, title: 'Pilot' }] },
        }),
      downloadMovie: (...args) => downloadMovie(...args),
      downloadSeries: (...args) => downloadSeries(...args),
    },
  }
})

const MovieModal = (await import('./VodMovieModal')).default
const SeriesModal = (await import('./VodSeriesModal')).default

const movie = { stream_id: 42, name: 'The Matrix', container_extension: 'mkv' }

describe('VOD .strm option', () => {
  beforeEach(() => {
    downloadMovie.mockReset().mockResolvedValue({ strm: true, count: 1, nfo_count: 1, files: ['x.strm'] })
    downloadSeries.mockReset().mockResolvedValue({ strm: true, count: 1, nfo_count: 2, files: ['x.strm'] })
  })

  it('movie: Create .strm sends strm_only and write_nfo', async () => {
    renderWithQuery(<MovieModal opened onClose={() => {}} movie={movie} accountId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: /create \.strm/i }))
    await waitFor(() => expect(downloadMovie).toHaveBeenCalled())
    expect(downloadMovie.mock.calls[0][0]).toMatchObject({ strm_only: true, write_nfo: true, vod_id: '42' })
  })

  it('movie: unticking the box turns NFO off; Download sends neither', async () => {
    renderWithQuery(<MovieModal opened onClose={() => {}} movie={movie} accountId={1} />)
    fireEvent.click(await screen.findByLabelText(/include \.nfo/i))
    fireEvent.click(screen.getByRole('button', { name: /create \.strm/i }))
    await waitFor(() => expect(downloadMovie).toHaveBeenCalledTimes(1))
    expect(downloadMovie.mock.calls[0][0]).toMatchObject({ strm_only: true, write_nfo: false })
  })

  it('movie: plain Download is unchanged', async () => {
    downloadMovie.mockResolvedValue({ id: 1 })
    renderWithQuery(<MovieModal opened onClose={() => {}} movie={movie} accountId={1} />)
    fireEvent.click(await screen.findByRole('button', { name: /^download$/i }))
    await waitFor(() => expect(downloadMovie).toHaveBeenCalled())
    expect(downloadMovie.mock.calls[0][0]).toMatchObject({ strm_only: false, write_nfo: false })
  })

  it('series: Create .strm sends the selected episodes with NFO', async () => {
    renderWithQuery(
      <SeriesModal opened onClose={() => {}} series={{ series_id: 7, name: 'Show' }} accountId={1} />
    )
    await screen.findByText(/Season 01/)
    fireEvent.click(screen.getByRole('button', { name: /select all/i }))
    fireEvent.click(screen.getByRole('button', { name: /create \.strm/i }))
    await waitFor(() => expect(downloadSeries).toHaveBeenCalled())
    const body = downloadSeries.mock.calls[0][0]
    expect(body).toMatchObject({ strm_only: true, write_nfo: true, series_id: '7' })
    expect(body.episodes.map((e) => e.id)).toEqual(['e1'])
  })
})
