import { useEffect, useMemo, useRef, useState } from 'react'
import { Badge, Loader, Select, Stack, Text, TextInput } from '@mantine/core'
import { useDebouncedValue } from '@mantine/hooks'
import { keepPreviousData, useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { IconSearch } from '@tabler/icons-react'

import { vodLibraryApi } from '../api'
import classes from '../pages/Browse.module.css'

const PAGE_SIZE = 120
const FIVE_MINUTES = 5 * 60 * 1000

// One tab of On Demand (movies or shows), answered from Mustarrd's own copy of
// the provider's catalog: no provider request per click, posters from
// Mustarrd's disk cache, pages loaded as you scroll, and the search box
// covering every category.
export default function VodLibraryPanel({ accountId, kind, onSelect, icon: Icon, noun }) {
  const [categoryId, setCategoryId] = useState(null)
  const [search, setSearch] = useState('')
  const [query] = useDebouncedValue(search.trim(), 300)
  const sentinelRef = useRef(null)
  const scrollRef = useRef(null)

  useEffect(() => {
    setCategoryId(null)
    setSearch('')
  }, [accountId])

  const { data: categories = [], isLoading: categoriesLoading } = useQuery({
    queryKey: ['vod-library', 'categories', accountId, kind],
    queryFn: () => vodLibraryApi.categories(accountId, kind),
    enabled: !!accountId,
    staleTime: FIVE_MINUTES,
  })

  const itemsQuery = useInfiniteQuery({
    queryKey: ['vod-library', 'items', accountId, kind, query ? null : categoryId, query],
    queryFn: ({ pageParam = 0 }) =>
      vodLibraryApi.items(accountId, kind, {
        categoryId: query ? null : categoryId,
        q: query,
        offset: pageParam,
        limit: PAGE_SIZE,
      }),
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      if (!last?.ready) return undefined
      const loaded = pages.reduce((sum, page) => sum + (page.items?.length || 0), 0)
      return loaded < (last.total || 0) ? loaded : undefined
    },
    enabled: !!accountId,
    staleTime: FIVE_MINUTES,
    placeholderData: keepPreviousData,
    // While the library is being built for the first time, check back.
    refetchInterval: (q) => (q.state.data?.pages?.[0]?.ready === false ? 3000 : false),
  })

  const pages = itemsQuery.data?.pages || []
  const building = pages[0]?.ready === false
  const total = pages[0]?.total || 0
  const items = useMemo(() => pages.flatMap((page) => page.items || []), [pages])
  const { hasNextPage, fetchNextPage, isFetchingNextPage } = itemsQuery

  // Load the next page when the bottom of the grid scrolls into view.
  useEffect(() => {
    const node = sentinelRef.current
    if (!node || !hasNextPage) return undefined
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && !isFetchingNextPage) fetchNextPage()
      },
      { root: scrollRef.current, rootMargin: '600px 0px' },
    )
    observer.observe(node)
    return () => observer.disconnect()
  }, [hasNextPage, fetchNextPage, isFetchingNextPage, items.length])

  // Back to the top when the list changes underneath.
  useEffect(() => {
    scrollRef.current?.scrollTo?.({ top: 0 })
  }, [categoryId, query, kind])

  const plural = noun === 'movie' ? 'movies' : 'shows'
  let body
  if (building) {
    body = (
      <Stack align="center" gap="sm" py={48}>
        <Loader />
        <Text c="dimmed" ta="center" size="sm" maw={420}>
          Copying your provider&apos;s On Demand catalog. This happens once; after that this page loads from
          Mustarrd and the copy is refreshed in the background every day.
        </Text>
      </Stack>
    )
  } else if (itemsQuery.isLoading) {
    body = (
      <Stack align="center" justify="center" h={300}>
        <Loader />
      </Stack>
    )
  } else if (items.length === 0) {
    body = (
      <Stack align="center" gap="md" py={48}>
        {Icon && <Icon size={40} opacity={0.3} />}
        <Text c="dimmed" ta="center" size="sm">
          {query ? 'Nothing matches your search.' : `No ${plural} in this category.`}
        </Text>
      </Stack>
    )
  } else {
    body = (
      <>
        <div className={classes.vodGrid}>
          {items.map((item) => (
            <button
              type="button"
              key={item.library_id}
              className={classes.vodCard}
              onClick={() => onSelect(item)}
            >
              <span className={classes.vodPoster}>
                <span className={classes.vodPosterCaption}>{item.title || item.name}</span>
                {item.poster_url && (
                  <img
                    src={item.poster_url}
                    alt=""
                    loading="lazy"
                    decoding="async"
                    onError={(e) => {
                      e.currentTarget.style.display = 'none'
                    }}
                  />
                )}
                {(item.downloaded || item.strm) && (
                  <span className={classes.vodBadges}>
                    {item.downloaded && (
                      <Badge size="xs" color="green" variant="filled">Downloaded</Badge>
                    )}
                    {item.strm && (
                      <Badge size="xs" color="blue" variant="filled">.strm</Badge>
                    )}
                  </span>
                )}
              </span>
              <span className={classes.vodName} title={item.name}>{item.title || item.name}</span>
              {item.year && <span className={classes.vodYear}>{item.year}</span>}
            </button>
          ))}
        </div>
        <div ref={sentinelRef} className={classes.vodSentinel} />
        {isFetchingNextPage && (
          <div className={classes.vodFooter}>
            <Loader size="sm" />
          </div>
        )}
      </>
    )
  }

  return (
    <div className={classes.panel}>
      <div className={classes.vodToolbar}>
        <TextInput
          placeholder={`Search all ${plural}...`}
          leftSection={<IconSearch size={16} />}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          style={{ flex: 1, minWidth: 180 }}
          aria-label={`Search all ${plural}`}
        />
        <Select
          w={190}
          value={categoryId == null ? 'all' : String(categoryId)}
          onChange={(value) => setCategoryId(value === 'all' || value == null ? null : value)}
          allowDeselect={false}
          searchable
          disabled={categoriesLoading || !!query}
          aria-label="Category"
          data={[
            { value: 'all', label: 'All Categories' },
            ...categories.map((category) => ({
              value: String(category.category_id),
              label: `${category.category_name} (${category.count})`,
            })),
          ]}
        />
        {!building && (
          <Text size="xs" c="dimmed">
            {total.toLocaleString()} {total === 1 ? noun : plural}
          </Text>
        )}
      </div>
      <div className={classes.panelBody} ref={scrollRef}>
        {body}
      </div>
    </div>
  )
}
