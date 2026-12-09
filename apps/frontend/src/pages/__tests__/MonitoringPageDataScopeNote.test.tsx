import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { client } from '@/api/client'
import { MonitoringPage } from '@/pages/MonitoringPage'
import { useMonitoringStore, type RuntimeConfig } from '@/stores/monitoring'

vi.mock('@/api/client', () => ({
  client: { GET: vi.fn(), POST: vi.fn() },
}))

vi.mock('@/components/charts/TrendLine', () => ({
  TrendLine: ({ title }: { title: string }) => <div>{title}</div>,
}))

// #3607 选项 1：页面写明数据口径。期望文本在此逐字写死，不从页面导入，文案被改即失败。
const EXPECTED_NOTE =
  '本页只显示已导入 run 的作业。在计算侧被拦住或永久失败的 cycle 没有可导入的 run，各阶段在这里显示为 pending；这类 cycle 以停摆探针的告警邮件和计算控制主机上的 list-operator-actions 为准。'

const runtimeConfig: RuntimeConfig = {
  service_role: 'display_readonly',
  control_mutations_enabled: false,
  slurm_routes_enabled: false,
  queue_depth_mode: 'display_readonly_unavailable',
  display_readonly: true,
}

function success<T>(data: T) {
  return { data: { status: 'success', data }, error: undefined }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(client.GET).mockResolvedValue(success([]) as never)
  // 取数全部置空：说明是静态文案，不依赖任何数据。
  useMonitoringStore.setState({
    runtimeConfig,
    runtimeConfigError: null,
    fetchRuntimeConfig: async () => undefined,
    fetchAll: async () => undefined,
    fetchJobs: async () => undefined,
  })
})

const routes = [
  { path: '/ops', mode: 'ops', heading: '内部诊断' },
  { path: '/monitoring', mode: 'monitoring', heading: '监控工作台' },
] as const

describe('MonitoringPage data scope note', () => {
  for (const route of routes) {
    it(`states that only imported runs are shown on ${route.path}`, async () => {
      render(
        <MemoryRouter initialEntries={[route.path]}>
          <MonitoringPage mode={route.mode} />
        </MemoryRouter>,
      )

      expect(screen.getByRole('heading', { level: 1, name: route.heading })).toBeInTheDocument()
      const notes = screen.getAllByTestId('ops-data-scope-note')
      expect(notes).toHaveLength(1)
      expect(notes[0].textContent).toBe(EXPECTED_NOTE)
      await waitFor(() => expect(client.GET).toHaveBeenCalled())
    })
  }
})
