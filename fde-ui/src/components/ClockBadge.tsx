import { useEffect, useState } from 'react'
import { formatTime } from './shared'

/** 独立 1Hz 时钟胶囊：隔离每秒计时状态，避免触发 App 主树重渲染。 */
export function ClockBadge() {
  const [clock, setClock] = useState(() => new Date())

  useEffect(() => {
    const timer = window.setInterval(() => setClock(new Date()), 1000)
    return () => window.clearInterval(timer)
  }, [])

  return <span className="topbar__clock">{formatTime(clock)} CST</span>
}
