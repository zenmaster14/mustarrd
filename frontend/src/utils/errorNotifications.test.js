import { describe, expect, it, vi } from 'vitest'
import { ERROR_AUTO_CLOSE_MS, installErrorNotificationDefaults } from './errorNotifications'

describe('installErrorNotificationDefaults', () => {
  it('keeps red notifications up longer and leaves others alone', () => {
    const original = vi.fn()
    const api = { show: original }
    installErrorNotificationDefaults(api)
    api.show({ color: 'red', message: 'x' })
    api.show({ color: 'red', message: 'y', autoClose: false })
    api.show({ color: 'green', message: 'z' })
    expect(original.mock.calls[0][0].autoClose).toBe(ERROR_AUTO_CLOSE_MS)
    expect(original.mock.calls[1][0].autoClose).toBe(false)
    expect(original.mock.calls[2][0].autoClose).toBeUndefined()
  })
})
