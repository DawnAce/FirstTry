import type { Meta, StoryObj } from '@storybook/react-vite'
import { http, HttpResponse, delay } from 'msw'
import { useParams } from 'react-router-dom'
import { reactRouterParameters, withRouter } from 'storybook-addon-remix-react-router'
import { expect, spyOn, waitFor, within } from 'storybook/test'
import type { CustomerDetailOut, CustomerListOut } from '../api/customers'
import CustomerList from './CustomerList'

// 客户管理（客户=收报人）：GET /api/customers 收报人聚合列表，
// 点击行打开抽屉触发 GET /api/customers/detail 取该收报人在订明细。
const commonAddress = '测试市示例区测试产业园收件处一号楼西门三楼资料接收办公室'
const alternateAddress = '测试市示例区测试分部二号楼档案室二号收件台'
const list = {
  rows: [
    {
      recipient_name: '测试收报人甲', recipient_phone: '00000000001',
      primary_address: alternateAddress,
      address_count: 2, order_count: 2, total_quantity: 5,
      publications: ['business_school', 'cbj'], last_order_date: '2026-06-12',
    },
    {
      recipient_name: '测试收报人乙', recipient_phone: null,
      primary_address: commonAddress,
      address_count: 1, order_count: 1, total_quantity: 2,
      publications: ['cbj'], last_order_date: '2026-05-03',
    },
  ],
  total: 2,
} satisfies CustomerListOut

const detail = {
  recipient_name: '测试收报人甲', recipient_phone: '00000000001',
  total_quantity: 5, order_count: 2, publications: ['business_school', 'cbj'],
  lines: [
    {
      target_id: 1, order_id: 101, order_code: 'TEST-2026-0001', order_date: '2026-06-12',
      order_status: 'active', commercial_status: 'paid', publication: 'cbj',
      fulfillment_type: 'subscription', quantity: 2,
      coverage_start_date: '2026-07-01', coverage_end_date: '2026-12-31',
      issue_label: null, issue_number: null, shipping_channel: 'zto_outsource',
      recipient_address: commonAddress, target_status: 'active',
    },
    {
      target_id: 2, order_id: 101, order_code: 'TEST-2026-0001', order_date: '2026-06-12',
      order_status: 'active', commercial_status: 'paid', publication: 'cbj',
      fulfillment_type: 'single_issue', quantity: 2,
      coverage_start_date: null, coverage_end_date: null,
      issue_label: null, issue_number: 2680, shipping_channel: 'zto_outsource',
      recipient_address: ` ${commonAddress} `, target_status: 'active',
    },
    {
      target_id: 3, order_id: 102, order_code: 'TEST-2026-0002', order_date: '2026-05-20',
      order_status: 'active', commercial_status: null, publication: 'business_school',
      fulfillment_type: 'single_issue', quantity: 1,
      coverage_start_date: null, coverage_end_date: null,
      issue_label: '2026-05', issue_number: null, shipping_channel: 'post_office',
      recipient_address: alternateAddress, target_status: 'active',
    },
  ],
} satisfies CustomerDetailOut

const singleAddressDetail = {
  recipient_name: '测试收报人乙', recipient_phone: null,
  total_quantity: 2, order_count: 1, publications: ['cbj'],
  lines: [{ ...detail.lines[0], target_id: 4, order_id: 103, order_code: null, order_date: '2026-05-03' }],
} satisfies CustomerDetailOut

const listHandler = http.get('/api/customers', () => HttpResponse.json(list))
const detailHandler = http.get('/api/customers/detail', ({ request }) => HttpResponse.json(
  new URL(request.url).searchParams.has('recipient_phone') ? detail : singleAddressDetail,
))

function OrderRoutePreview() {
  const { id } = useParams()
  return <h1>已打开测试订单 {id}</h1>
}

const meta = {
  title: '页面/营销与交易/客户管理',
  component: CustomerList,
  decorators: [withRouter],
  tags: ['ai-generated'],
  parameters: {
    layout: 'fullscreen',
    reactRouter: reactRouterParameters({ routing: { path: '/customers' } }),
    docs: {
      description: {
        component:
          '客户管理（客户=收报人）：点击列表行加载详情，抽屉合并常用地址，并用紧凑卡片展示在订履约明细。',
      },
    },
  },
} satisfies Meta<typeof CustomerList>

export default meta
type Story = StoryObj<typeof meta>

// 有数据：列表渲染收报人（姓名唯一，作为异步到达断言锚点）
export const Loaded: Story = {
  name: '已加载',
  parameters: { msw: { handlers: [listHandler] } },
  play: async ({ canvas }) => {
    await expect(await canvas.findByText('测试收报人甲')).toBeVisible()
  },
}

let listFails = true
export const ListRetry: Story = {
  name: '客户列表 · 加载失败后重试',
  beforeEach: () => { listFails = true },
  parameters: {
    msw: {
      handlers: [
        http.get('/api/customers', () => listFails
          ? HttpResponse.json({ detail: '合成收报人查询暂不可用' }, { status: 500 }) : HttpResponse.json(list)),
      ],
    },
  },
  play: async ({ canvas, userEvent }) => {
    await expect(await canvas.findByText('合成收报人查询暂不可用')).toBeVisible()
    await expect(canvas.queryByText(/暂无收报人/)).not.toBeInTheDocument()
    listFails = false
    const retry = canvas.getByRole('button', { name: /重\s*试/ })
    retry.focus()
    await userEvent.keyboard('{Enter}')
    await expect(await canvas.findByText('测试收报人甲')).toBeVisible()
    await expect(canvas.queryByText('合成收报人查询暂不可用')).not.toBeInTheDocument()
  },
}

export const DetailDrawer: Story = {
  name: '客户详情抽屉 · 多地址',
  parameters: { msw: { handlers: [listHandler, detailHandler] } },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const drawer = within(await within(document.body).findByRole('dialog'))
    const summary = drawer.getByRole('region', { name: '收报人摘要' })
    await expect(await drawer.findByText('共 2 个地址')).toBeVisible()
    await expect(within(summary).getByText(commonAddress)).toBeVisible()
    await expect(within(summary).queryByText(alternateAddress)).not.toBeInTheDocument()
    await expect(summary).toHaveTextContent('关联订单2 笔')
    const cards = drawer.getAllByRole('listitem')
    await expect(cards).toHaveLength(3)
    await expect(drawer.getAllByText(commonAddress)).toHaveLength(1)
    await expect(drawer.getAllByText('异地地址', { exact: true })).toHaveLength(1)
    await expect(drawer.getByText('异地地址已在对应订单卡片中标出')).toBeVisible()
    await expect(within(cards[0]).getByText('中通快递')).toBeVisible()
    await expect(within(cards[0]).getByText('已付款')).toBeVisible()
    await expect(within(cards[2]).getByText(alternateAddress)).toBeVisible()
    await expect(within(cards[2]).getByText('邮局投递')).toBeVisible()
  },
}

export const SingleAddressDarkCompact: Story = {
  name: '客户详情抽屉 · 单地址 / 暗色紧凑',
  globals: { theme: 'dark', density: 'compact' },
  parameters: { msw: { handlers: [listHandler, detailHandler] } },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人乙'))
    const drawer = within(await within(document.body).findByRole('dialog'))
    await expect(await drawer.findByRole('link', { name: '#103' })).toHaveAttribute('href', '/orders/103')
    await expect(drawer.getByText('全部订单使用同一收件地址，已合并展示于上方')).toBeVisible()
    await expect(drawer.getAllByText(commonAddress)).toHaveLength(1)
    await expect(drawer.queryByText('异地地址', { exact: true })).not.toBeInTheDocument()
    await expect(drawer.getByText('未记录联系电话')).toBeVisible()
    await expect(drawer.queryByRole('button', { name: '复制联系电话' })).not.toBeInTheDocument()
  },
}

export const DetailDrawerCopies: Story = {
  name: '客户详情抽屉 · 复制电话及地址',
  parameters: { msw: { handlers: [listHandler, detailHandler] } },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const body = within(document.body)
    const drawer = within(await body.findByRole('dialog'))
    const writeText = spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined)
    try {
      await userEvent.click(drawer.getByRole('button', { name: '复制联系电话' }))
      await waitFor(() => expect(body.getByText('已复制联系电话')).toBeVisible())
      await userEvent.click(await drawer.findByRole('button', { name: '复制常用收件地址' }))
      await waitFor(() => expect(body.getByText('已复制常用收件地址')).toBeVisible())
      await userEvent.click(await drawer.findByRole('button', { name: '复制异地地址' }))
      await waitFor(() => expect(body.getByText('已复制异地地址')).toBeVisible())
      await expect(writeText.mock.calls).toEqual([['00000000001'], [commonAddress], [alternateAddress]])

      writeText.mockRejectedValueOnce(new Error('测试：剪贴板写入未获授权'))
      await userEvent.click(drawer.getByRole('button', { name: '复制联系电话' }))
      await waitFor(() => expect(body.getByText('无法复制联系电话，请手动选择复制')).toBeVisible())
    } finally {
      writeText.mockRestore()
    }
  },
}

export const DetailDrawerNavigates: Story = {
  name: '客户详情抽屉 · 跳往订单',
  parameters: {
    reactRouter: reactRouterParameters({
      location: { path: '/customers', pathParams: { id: '102' } },
      routing: [
        { path: '/customers', useStoryElement: true },
        { path: '/orders/:id', element: <OrderRoutePreview /> },
      ],
    }),
    msw: { handlers: [listHandler, detailHandler] },
  },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const body = within(document.body)
    const drawer = within(await body.findByRole('dialog'))
    const link = await drawer.findByRole('link', { name: 'TEST-2026-0002' })
    await expect(link).toHaveAttribute('href', '/orders/102')
    await userEvent.click(link)
    await expect(await body.findByRole('heading', { name: '已打开测试订单 102' })).toBeVisible()
    await waitFor(() => expect(body.queryByRole('dialog')).not.toBeInTheDocument())
  },
}

let detailFails = true
export const DetailDrawerRetry: Story = {
  name: '客户详情抽屉 · 加载失败后重试',
  beforeEach: () => { detailFails = true },
  parameters: {
    msw: {
      handlers: [
        listHandler,
        http.get('/api/customers/detail', () => detailFails
          ? HttpResponse.json({ detail: '测试：履约查询暂不可用' }, { status: 500 }) : HttpResponse.json(detail)),
      ],
    },
  },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const drawer = within(await within(document.body).findByRole('dialog'))
    await expect(await drawer.findByText('测试：履约查询暂不可用')).toBeVisible()
    await expect(drawer.queryByText('暂无在订履约明细')).not.toBeInTheDocument()
    detailFails = false
    await userEvent.click(drawer.getByRole('button', { name: /重\s*试/ }))
    await expect(await drawer.findByRole('link', { name: 'TEST-2026-0002' })).toBeVisible()
  },
}

export const DetailDrawerLoading: Story = {
  name: '客户详情抽屉 · 明细加载中',
  parameters: {
    msw: {
      handlers: [
        listHandler,
        http.get('/api/customers/detail', async () => { await delay('infinite'); return HttpResponse.json(detail) }),
      ],
    },
  },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const drawer = within(await within(document.body).findByRole('dialog'))
    await expect(drawer.getByRole('status', { name: '正在加载履约订单明细' })).toBeVisible()
    await expect(drawer.queryByText('暂无在订履约明细')).not.toBeInTheDocument()
  },
}

export const DetailDrawerEmpty: Story = {
  name: '客户详情抽屉 · 无履约明细',
  parameters: {
    msw: {
      handlers: [
        listHandler,
        http.get('/api/customers/detail', () => HttpResponse.json({ ...detail, total_quantity: 0, order_count: 0, publications: [], lines: [] })),
      ],
    },
  },
  play: async ({ canvas, userEvent }) => {
    await userEvent.click(await canvas.findByText('测试收报人甲'))
    const drawer = within(await within(document.body).findByRole('dialog'))
    await expect(await drawer.findByText('暂无在订履约明细')).toBeVisible()
    await expect(drawer.getByText('0 条')).toBeVisible()
    await expect(drawer.queryByText(alternateAddress)).not.toBeInTheDocument()
    await expect(drawer.queryByRole('button', { name: '复制常用收件地址' })).not.toBeInTheDocument()
    await expect(drawer.queryByText('在订收报人')).not.toBeInTheDocument()
  },
}

// 空：列表返回空行，展示中文空态文案
export const Empty: Story = {
  name: '空状态',
  parameters: {
    msw: {
      handlers: [
        http.get('/api/customers', () => HttpResponse.json({ rows: [], total: 0 })),
      ],
    },
  },
}

// 加载中：列表接口不返回，表格保持 loading
export const Loading: Story = {
  name: '加载中',
  parameters: {
    msw: {
      handlers: [
        http.get('/api/customers', async () => { await delay('infinite'); return HttpResponse.json(list) }),
      ],
    },
  },
}
