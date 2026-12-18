import { useMemo, useState } from 'react'
import {
  Modal,
  Stack,
  Text,
  Button,
  Group,
  Badge,
  Loader,
  Alert,
  Image,
  Checkbox,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { IconPlayerPlay, IconCalendar, IconEye, IconFileText } from '@tabler/icons-react'

import { vodApi } from '../api'
import VodPreviewModal from './VodPreviewModal'

function extractReleaseDate(info) {
  return (
    info?.info?.releasedate ||
    info?.info?.releaseDate ||
    info?.info?.year ||
    info?.releasedate ||
    info?.releaseDate ||
    info?.year ||
    null
  )
}

export default function MovieModal({ opened, onClose, movie, accountId }) {
  const queryClient = useQueryClient()
  const [previewOpen, setPreviewOpen] = useState(false)
  const [withNfo, setWithNfo] = useState(true)

  const { data: movieInfo, isLoading, error } = useQuery({
    queryKey: ['vod', 'movie', accountId, movie?.stream_id],
    queryFn: () => vodApi.getMovieInfo(accountId, movie.stream_id),
    enabled: !!opened && !!movie && !!accountId,
    retry: false,
  })

  const releaseDate = useMemo(() => extractReleaseDate(movieInfo), [movieInfo])

  const downloadMutation = useMutation({
    mutationFn: (data) => vodApi.downloadMovie(data),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['vod-library', 'items'] })
      if (result?.strm) {
        notifications.show({
          title: '.strm Created',
          message: `Wrote ${result.files?.[0] || 'a .strm file'}${result.nfo_count ? ' and its .nfo' : ''} to your completed folder`,
          color: 'green',
        })
        onClose()
        return
      }
      queryClient.invalidateQueries({ queryKey: ['downloads'] })
      notifications.show({
        title: 'Download Queued',
        message: 'Your movie has been added to the download queue',
        color: 'green',
      })
      onClose()
    },
    onError: (error) => {
      notifications.show({
        title: 'Error',
        message: error.message,
        color: 'red',
      })
    },
  })

  const handleDownload = (strmOnly = false) => {
    if (!movie || !accountId) return
    downloadMutation.mutate({
      strm_only: strmOnly,
      write_nfo: strmOnly && withNfo,
      account_id: parseInt(accountId),
      vod_id: movie.stream_id?.toString(),
      name: movie.name,
      container_extension: movie.container_extension,
      direct_source: movie.direct_source || null,
      release_date: releaseDate,
    })
  }

  if (!movie) return null

  return (
    <>
      <Modal opened={opened} onClose={onClose} title="On Demand Movie" size="lg">
        <Stack>
          <Group gap="md" wrap="nowrap">
            {movie.stream_icon && (
              <Image
                src={movie.stream_icon}
                alt={movie.name}
                w={96}
                h={96}
                fit="contain"
                fallbackSrc="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg'/>"
              />
            )}
            <Stack gap={4} style={{ flex: 1 }}>
              <Text fw={600} size="lg" title={movie.name}>
                {movie.title || movie.name}
              </Text>
              <Group gap="xs">
                <Badge variant="light" leftSection={<IconPlayerPlay size={12} />}>
                  Movie
                </Badge>
                {releaseDate && (
                  <Badge variant="light" leftSection={<IconCalendar size={12} />}>
                    {releaseDate}
                  </Badge>
                )}
              </Group>
            </Stack>
          </Group>

          {isLoading ? (
            <Group>
              <Loader size="sm" />
              <Text size="sm" c="dimmed">Loading details...</Text>
            </Group>
          ) : error ? (
            <Alert color="yellow" variant="light">
              <Text size="sm">Unable to load movie details. You can still download it.</Text>
            </Alert>
          ) : (
            movieInfo?.info?.plot && (
              <Alert variant="light" color="gray">
                <Text size="sm">{movieInfo.info.plot}</Text>
              </Alert>
            )
          )}

          <Group justify="space-between" mt="md">
            <Checkbox
              label="Include .nfo with .strm"
              checked={withNfo}
              onChange={(e) => setWithNfo(e.currentTarget.checked)}
            />
            <Group>
            <Button variant="subtle" onClick={onClose}>
              Close
            </Button>
            <Button
              variant="light"
              leftSection={<IconEye size={16} />}
              onClick={() => setPreviewOpen(true)}
            >
              Preview
            </Button>
            <Button
              variant="light"
              leftSection={<IconFileText size={16} />}
              onClick={() => handleDownload(true)}
              loading={downloadMutation.isPending && downloadMutation.variables?.strm_only}
              disabled={downloadMutation.isPending && !downloadMutation.variables?.strm_only}
            >
              Create .strm
            </Button>
            <Button
              leftSection={<IconPlayerPlay size={16} />}
              onClick={() => handleDownload(false)}
              loading={downloadMutation.isPending && !downloadMutation.variables?.strm_only}
              disabled={downloadMutation.isPending && downloadMutation.variables?.strm_only}
            >
              Download
            </Button>
            </Group>
          </Group>
        </Stack>
      </Modal>

      {/* A sibling, not a child: a modal nested inside another modal inherits
          its stacking context and renders behind it. */}
      <VodPreviewModal
        opened={previewOpen}
        onClose={() => setPreviewOpen(false)}
        accountId={accountId}
        kind="movie"
        itemId={movie.stream_id?.toString()}
        containerExtension={movie.container_extension}
        title={movie.name}
      />
    </>
  )
}
