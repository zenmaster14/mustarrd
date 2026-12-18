import { notifications } from '@mantine/notifications'

// Error pop-ups used Mantine's default 4 seconds, too short to read a long
// message. Red notifications now stay 15 seconds (still closable) unless the
// caller set its own autoClose. Installed once from main.jsx.
export const ERROR_AUTO_CLOSE_MS = 15000

export function installErrorNotificationDefaults(api = notifications) {
  if (api.show.__mustarrdErrorDefaults) return
  const original = api.show
  const show = (notification) => {
    if (notification && notification.color === 'red' && notification.autoClose === undefined) {
      return original({ ...notification, autoClose: ERROR_AUTO_CLOSE_MS })
    }
    return original(notification)
  }
  show.__mustarrdErrorDefaults = true
  api.show = show
}
