import { useState } from 'react'
import {
  Alert,
  Anchor,
  Button,
  Group,
  NumberInput,
  PasswordInput,
  Progress,
  Stack,
  Switch,
  Text,
} from '@mantine/core'
import { notifications } from '@mantine/notifications'
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { IconRefresh } from '@tabler/icons-react'
import dayjs from 'dayjs'

import { accountsApi, settingsApi, vodLibraryApi } from '../../api'
import { SectionHeader, SettingRow, SubGroup } from './SettingsPrimitives'

const CHECK_COLORS = { true: 'green', false: 'red', null: 'yellow' }

function ProgressLine({ label, done, total, note }) {
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
  return (
    <Stack gap={2}>
      <Group justify="space-between" gap="xs">
        <Text size="sm">{label}</Text>
        <Text size="xs" c="dimmed">
          {done.toLocaleString()} of {total.toLocaleString()}
          {note ? ` · ${note}` : ''}
        </Text>
      </Group>
      <Progress value={pct} size="sm" color={pct >= 100 ? 'green' : 'blue'} aria-label={label} />
    </Stack>
  )
}

function AccountProgress({ account, status, onSync, syncing }) {
  if (!status) return null
  const synced = status.last_sync_at ? dayjs(status.last_sync_at).format('MMM D, h:mm A') : 'not yet'
  const total = (status.movies || 0) + (status.shows || 0)
  return (
    <Stack gap="xs">
      <Group justify="space-between" wrap="nowrap">
        <Stack gap={0}>
          <Text fw={500} size="sm">{account.name}</Text>
          <Text size="xs" c="dimmed">
            {status.movies.toLocaleString()} movies · {status.shows.toLocaleString()} shows · last synced {synced}
            {status.last_sync_at && ` (${status.last_added} new, ${status.last_removed} removed)`}
          </Text>
        </Stack>
        <Button
          size="xs"
          variant="light"
          leftSection={<IconRefresh size={14} />}
          loading={status.syncing || syncing}
          onClick={onSync}
        >
          Sync now
        </Button>
      </Group>
      {status.last_sync_error && (
        <Alert color="red" variant="light" py={6}>
          <Text size="xs">Last sync failed: {status.last_sync_error}</Text>
        </Alert>
      )}
      <ProgressLine label="Show episode lists" done={status.shows_with_episodes} total={status.shows} />
      <ProgressLine label="Movie details" done={status.movies_with_details} total={status.movies} />
      <ProgressLine
        label="Matched on TMDB"
        done={total - status.tmdb_pending}
        total={total}
        note={`${status.tmdb_matched.toLocaleString()} found`}
      />
      <ProgressLine label="Posters saved" done={status.posters_cached} total={total} />
    </Stack>
  )
}

export default function OnDemandLibrarySection({ switchSize = 'md' }) {
  const queryClient = useQueryClient()
  const [keyInput, setKeyInput] = useState('')
  const [checkResult, setCheckResult] = useState(null)
  const [checking, setChecking] = useState(false)

  const { data: settings } = useQuery({ queryKey: ['vod-library', 'settings'], queryFn: vodLibraryApi.getSettings })
  const { data: appSettings } = useQuery({ queryKey: ['settings'], queryFn: settingsApi.get })
  const { data: accounts = [] } = useQuery({ queryKey: ['accounts'], queryFn: accountsApi.list })
  const activeAccounts = (accounts || []).filter((a) => a.is_active !== false && a.vod_available !== false)
  const statuses = useQueries({
    queries: activeAccounts.map((account) => ({
      queryKey: ['vod-library', 'status', String(account.id)],
      queryFn: () => vodLibraryApi.status(account.id),
      refetchInterval: 10000,
    })),
  })

  const onError = (err) => notifications.show({ title: 'Not saved', message: err.message, color: 'red' })
  const update = useMutation({
    mutationFn: (data) => vodLibraryApi.updateSettings(data),
    onSuccess: (fresh) => queryClient.setQueryData(['vod-library', 'settings'], fresh),
    onError,
  })
  const sync = useMutation({
    mutationFn: (accountId) => vodLibraryApi.sync(accountId),
    onSuccess: () => {
      notifications.show({ title: 'Sync started', message: 'The catalog is being refreshed.', color: 'blue' })
      queryClient.invalidateQueries({ queryKey: ['vod-library'] })
    },
    onError,
  })
  const saveKey = useMutation({
    mutationFn: (value) => settingsApi.update({ tmdb_api_key: value }),
    onSuccess: (_fresh, value) => {
      setKeyInput('')
      queryClient.invalidateQueries({ queryKey: ['settings'] })
      queryClient.invalidateQueries({ queryKey: ['vod-library', 'status'] })
      notifications.show({
        title: value ? 'TMDB key saved' : 'TMDB key removed',
        message: value ? 'Mustarrd starts matching posters with it now.' : 'Posters will come from your provider.',
        color: 'green',
      })
    },
    onError,
  })

  const keySaved = Boolean(appSettings?.tmdb_api_key_set)
  const typed = keyInput.trim()

  const handleCheck = async () => {
    setChecking(true)
    setCheckResult(null)
    try {
      setCheckResult(await settingsApi.checkPosterArtKey(typed || undefined))
    } catch (error) {
      setCheckResult({ ok: null, message: error.message || 'The key could not be checked.' })
    } finally {
      setChecking(false)
    }
  }

  if (!settings) return <Text size="sm" c="dimmed">Loading…</Text>
  const save = (patch) => update.mutate(patch)

  return (
    <Stack gap="xl">
      <SectionHeader
        title="On Demand Library"
        description="A local copy of your provider's movies and shows, so On Demand opens instantly"
      />

      <Text size="sm" c="dimmed" maw="70ch">
        Mustarrd copies your provider&apos;s movie and show lists once a day and answers the On Demand pages from
        that copy. In the background it slowly fills in each show&apos;s episodes and each movie&apos;s details, finds
        every title on TMDB, and saves its poster. The first fill of a large catalog takes a day or two; after that
        only the handful of new or changed titles are fetched each day.
      </Text>

      <SettingRow
        label="Keep a local On Demand library"
        description="Off: no syncing or background work. On Demand then shows only what was copied last."
      >
        <Switch
          size={switchSize}
          checked={settings.enabled}
          onChange={(e) => save({ enabled: e.currentTarget.checked })}
          aria-label="Keep a local On Demand library"
        />
      </SettingRow>

      <SubGroup label="Progress">
        {activeAccounts.length === 0 ? (
          <Text size="sm" c="dimmed">No accounts with On Demand.</Text>
        ) : (
          <Stack gap="lg">
            {activeAccounts.map((account, index) => (
              <AccountProgress
                key={account.id}
                account={account}
                status={statuses[index]?.data}
                syncing={sync.isPending && sync.variables === account.id}
                onSync={() => sync.mutate(account.id)}
              />
            ))}
          </Stack>
        )}
      </SubGroup>

      <SubGroup label="Posters from TMDB">
        <SettingRow
          label="TMDB API key"
          description={
            keySaved
              ? 'A key is saved and in use. Paste a new one to replace it.'
              : 'Paste the API key or the longer API Read Access Token from your TMDB account. Without one, posters come from your provider.'
          }
        >
          <Stack gap={6} w={320} maw="100%">
            <PasswordInput
              placeholder={keySaved ? '•••••••• (saved)' : 'Paste your TMDB key'}
              value={keyInput}
              onChange={(e) => {
                setCheckResult(null)
                setKeyInput(e.currentTarget.value)
              }}
              aria-label="TMDB API key"
            />
            <Group gap="xs">
              <Button size="xs" disabled={!typed} loading={saveKey.isPending} onClick={() => saveKey.mutate(typed)}>
                Save key
              </Button>
              <Button
                size="xs"
                variant="light"
                disabled={!typed && !keySaved}
                loading={checking}
                onClick={handleCheck}
              >
                Check key
              </Button>
              {keySaved && !typed && (
                <Button size="xs" variant="subtle" color="red" onClick={() => saveKey.mutate('')}>
                  Remove
                </Button>
              )}
            </Group>
            {checkResult && (
              <Text size="xs" c={CHECK_COLORS[String(checkResult.ok)]}>
                {checkResult.message}
              </Text>
            )}
          </Stack>
        </SettingRow>
        <SettingRow label="Match titles on TMDB" description="Finds each title on TMDB for a clean, consistent poster.">
          <Switch
            size={switchSize}
            checked={settings.match_tmdb}
            onChange={(e) => save({ match_tmdb: e.currentTarget.checked })}
            aria-label="Match titles on TMDB"
          />
        </SettingRow>
        <SettingRow
          label="Save posters in the background"
          description="Off: each poster is saved the first time you see it instead."
        >
          <Switch
            size={switchSize}
            checked={settings.prefetch_posters}
            onChange={(e) => save({ prefetch_posters: e.currentTarget.checked })}
            aria-label="Save posters in the background"
          />
        </SettingRow>
        <Text size="xs" c="dimmed">
          This product uses the TMDB API but is not endorsed or certified by TMDB.{' '}
          <Anchor href="https://www.themoviedb.org/settings/api" target="_blank" rel="noreferrer" size="xs">
            Get a free TMDB key
          </Anchor>
        </Text>
      </SubGroup>

      <SubGroup label="Background work">
        <SettingRow
          label="Fill in episodes and details"
          description="Fetches each show's episodes and each movie's details ahead of time, so they open instantly."
        >
          <Switch
            size={switchSize}
            checked={settings.fetch_episodes}
            onChange={(e) => save({ fetch_episodes: e.currentTarget.checked })}
            aria-label="Fill in episodes and details"
          />
        </SettingRow>
        <SettingRow
          label="Seconds between provider requests"
          description="Lower fills the library faster; higher is gentler on your provider. 15 is a safe default."
        >
          <NumberInput
            w={110}
            min={2}
            max={600}
            defaultValue={settings.provider_request_seconds}
            suffix=" s"
            onBlur={(e) => {
              const value = parseInt(e.currentTarget.value, 10)
              if (value >= 2 && value <= 600 && value !== settings.provider_request_seconds) {
                save({ provider_request_seconds: value })
              }
            }}
            aria-label="Seconds between provider requests"
          />
        </SettingRow>
        <SettingRow label="Copy the catalog every" description="Hours between full syncs of the movie and show lists.">
          <NumberInput
            w={110}
            min={1}
            max={168}
            defaultValue={settings.sync_interval_hours}
            suffix=" h"
            onBlur={(e) => {
              const value = parseInt(e.currentTarget.value, 10)
              if (value >= 1 && value <= 168 && value !== settings.sync_interval_hours) {
                save({ sync_interval_hours: value })
              }
            }}
            aria-label="Copy the catalog every"
          />
        </SettingRow>
      </SubGroup>
    </Stack>
  )
}
