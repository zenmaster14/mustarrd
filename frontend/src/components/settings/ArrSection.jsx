import { useEffect, useState } from 'react'
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Code,
  CopyButton,
  Group,
  NumberInput,
  Select,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { IconCheck, IconCopy, IconRefresh } from '@tabler/icons-react'
import dayjs from 'dayjs'

import { arrApi } from '../../api'
import { SectionHeader, SettingRow, SubGroup } from './SettingsPrimitives'

const STATE_COLORS = { completed: 'green', downloading: 'blue', queued: 'gray', error: 'red' }

function CopyValue({ label, value }) {
  return (
    <SettingRow label={label}>
      <Group gap={4} wrap="nowrap">
        <Code style={{ wordBreak: 'break-all' }}>{value}</Code>
        <CopyButton value={String(value ?? '')} timeout={1500}>
          {({ copied, copy }) => (
            <Tooltip label={copied ? 'Copied' : 'Copy'} withArrow>
              <ActionIcon variant="subtle" color={copied ? 'teal' : 'gray'} onClick={copy} aria-label={`Copy ${label}`}>
                {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
              </ActionIcon>
            </Tooltip>
          )}
        </CopyButton>
      </Group>
    </SettingRow>
  )
}

export default function ArrSection({ switchSize = 'md', onOpenPosterArt }) {
  const queryClient = useQueryClient()
  const { data, isLoading, error } = useQuery({ queryKey: ['arr-settings'], queryFn: arrApi.get })
  const [subfolder, setSubfolder] = useState('')

  useEffect(() => {
    if (data) setSubfolder(data.handoff_subfolder || 'arr')
  }, [data?.handoff_subfolder])

  const onSaved = (fresh) => queryClient.setQueryData(['arr-settings'], fresh)
  const onError = (err) => notifications.show({ title: 'Not saved', message: err.message, color: 'red' })
  const update = useMutation({ mutationFn: arrApi.update, onSuccess: onSaved, onError })
  const regenerate = useMutation({
    mutationFn: arrApi.regenerateKey,
    onSuccess: (fresh) => {
      onSaved(fresh)
      notifications.show({
        title: 'New API key',
        message: 'Update it in Prowlarr (or Sonarr/Radarr indexers) and in their Mustarrd download clients.',
        color: 'yellow',
      })
    },
    onError,
  })
  const refresh = useMutation({
    mutationFn: arrApi.refreshCatalog,
    onSuccess: () => {
      notifications.show({ title: 'Catalog sync started', message: 'Counts update when it finishes.', color: 'blue' })
      setTimeout(() => queryClient.invalidateQueries({ queryKey: ['arr-settings'] }), 8000)
    },
    onError,
  })

  if (isLoading) return <Text size="sm" c="dimmed">Loading…</Text>
  if (error) return <Alert color="red">{error.message}</Alert>

  const save = (patch) => update.mutate(patch)
  const lastSync = data.last_catalog_refresh ? dayjs(data.last_catalog_refresh).format('MMM D, h:mm A') : 'never'

  return (
    <Stack gap="xl">
      <SectionHeader
        title="Sonarr & Radarr"
        description="Let Prowlarr, Sonarr and Radarr search your provider's On Demand catalog and grab titles as .strm files or real downloads"
      />

      <SettingRow
        label="Turn on the ARR bridge"
        description="Mustarrd answers as a Torznab indexer and as a qBittorrent download client. Off means both refuse every request."
      >
        <Switch size={switchSize} checked={data.enabled} onChange={(e) => save({ enabled: e.currentTarget.checked })} aria-label="Turn on the ARR bridge" />
      </SettingRow>

      {!data.tmdb_key_set && (
        <Alert color="yellow" variant="light" title="Add a TMDB key for better matching">
          <Text size="sm">
            Sonarr asks for shows by TVDB id. Without a TMDB key, Mustarrd can only match providers that list
            TMDB ids themselves. Add your key under{' '}
            <Text span c="blue" style={{ cursor: 'pointer' }} onClick={onOpenPosterArt}>Poster Art</Text>.
          </Text>
        </Alert>
      )}

      <SubGroup label="Indexer — add in Prowlarr as Generic Torznab">
        <CopyValue label="URL" value={data.torznab_url} />
        <CopyValue label="API path" value="/api" />
        <CopyValue label="API key" value={data.api_key} />
        <SettingRow label="Categories" description="Use 2000 for Radarr and 5000 for Sonarr (subcategories are fine).">
          <Code>2000, 5000</Code>
        </SettingRow>
        <SettingRow
          label="New API key"
          description="The old key stops working at once in Prowlarr and in the download clients."
        >
          <Button variant="light" color="red" size="xs" loading={regenerate.isPending} onClick={() => regenerate.mutate()}>
            Regenerate
          </Button>
        </SettingRow>
      </SubGroup>

      <SubGroup label="Download client — add in Sonarr and Radarr as qBittorrent">
        <CopyValue label="Host" value={data.qbt_host} />
        <CopyValue label="Port" value={data.qbt_port} />
        <CopyValue label="URL base" value={data.qbt_url_base} />
        <SettingRow label="Username" description="Anything; Mustarrd only checks the password.">
          <Code>mustarrd</Code>
        </SettingRow>
        <SettingRow label="Password" description="The API key above.">
          <Code>(API key)</Code>
        </SettingRow>
        <SettingRow
          label="Category"
          description='Decides what you get. Any category gives .strm files (e.g. "tv-mustarrd"). A category with the word "file" in it gets real downloads through Mustarrd (e.g. "tv-file", "radarr-file").'
        >
          <Code>tv-mustarrd</Code>
        </SettingRow>
      </SubGroup>

      <SubGroup label="Releases">
        <SettingRow
          label="Quality to report"
          description="Sonarr and Radarr cannot measure a .strm, so the quality they record is the one in the release name."
        >
          <Group gap="xs" wrap="nowrap">
            <Select
              w={110}
              data={data.quality_options}
              value={data.quality_label}
              allowDeselect={false}
              onChange={(v) => v && save({ quality_label: v })}
              aria-label="Resolution"
            />
            <Select
              w={120}
              data={data.source_options}
              value={data.source_label}
              allowDeselect={false}
              onChange={(v) => v && save({ source_label: v })}
              aria-label="Source"
            />
          </Group>
        </SettingRow>
        <SettingRow
          label="Write .nfo files"
          description='Kodi-style metadata beside each .strm. Sonarr and Radarr only carry it into your library if "nfo" is in Import Extra Files.'
        >
          <Switch size={switchSize} checked={data.write_nfo} onChange={(e) => save({ write_nfo: e.currentTarget.checked })} aria-label="Write .nfo files" />
        </SettingRow>
        <SettingRow
          label="Handoff folder"
          description={`Inside your completed folder. Sonarr and Radarr import from here, so they must see it at the same path (or add a Remote Path Mapping). Now: ${data.handoff_path}`}
        >
          <TextInput
            w={160}
            value={subfolder}
            onChange={(e) => setSubfolder(e.currentTarget.value)}
            onBlur={() => subfolder !== data.handoff_subfolder && save({ handoff_subfolder: subfolder })}
            aria-label="Handoff subfolder"
          />
        </SettingRow>
      </SubGroup>

      <SubGroup label="Catalog">
        <SettingRow
          label="On Demand catalog"
          description={
            data.last_catalog_error
              ? `Last sync ${lastSync}, with problems: ${data.last_catalog_error}`
              : `Last sync ${lastSync}. Searches are answered from this copy so your provider is not asked every few minutes.`
          }
        >
          <Group gap="xs" wrap="nowrap">
            <Badge variant="light">{data.catalog_movies} movies</Badge>
            <Badge variant="light">{data.catalog_series} shows</Badge>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconRefresh size={14} />}
              loading={refresh.isPending}
              onClick={() => refresh.mutate()}
            >
              Sync now
            </Button>
          </Group>
        </SettingRow>
        <SettingRow label="Sync every" description="Hours between automatic catalog syncs.">
          <NumberInput
            w={110}
            min={1}
            max={168}
            value={data.catalog_refresh_hours}
            suffix=" h"
            onBlur={(e) => {
              const hours = parseInt(e.currentTarget.value, 10)
              if (hours >= 1 && hours <= 168 && hours !== data.catalog_refresh_hours) save({ catalog_refresh_hours: hours })
            }}
            aria-label="Sync every"
          />
        </SettingRow>
      </SubGroup>

      <SubGroup label="Recent grabs">
        {data.jobs.length === 0 ? (
          <Text size="sm" c="dimmed">Nothing grabbed yet.</Text>
        ) : (
          <Table.ScrollContainer minWidth={520}>
            <Table verticalSpacing={4} fz="sm">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>Release</Table.Th>
                  <Table.Th>Type</Table.Th>
                  <Table.Th>State</Table.Th>
                  <Table.Th>When</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {data.jobs.map((job) => (
                  <Table.Tr key={`${job.name}-${job.created_at}`}>
                    <Table.Td style={{ wordBreak: 'break-all' }}>{job.name}</Table.Td>
                    <Table.Td>{job.mode === 'file' ? 'File' : '.strm'}</Table.Td>
                    <Table.Td>
                      <Tooltip label={job.error} disabled={!job.error} multiline w={260} withArrow>
                        <Badge color={STATE_COLORS[job.state] || 'gray'} variant="light">{job.state}</Badge>
                      </Tooltip>
                    </Table.Td>
                    <Table.Td>{job.created_at ? dayjs(job.created_at).format('MMM D, h:mm A') : ''}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </SubGroup>
    </Stack>
  )
}
