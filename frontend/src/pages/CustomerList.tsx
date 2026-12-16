import { useMemo, useState } from 'react';
import { CopyOutlined, UserOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Alert, App, Button, Card, Drawer, Empty, Input, Space, Spin, Table, Tag, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import { Link } from 'react-router-dom';
import {
  customerQueryKeys,
  getCustomerDetail,
  listCustomers,
} from '../api/customers';
import type { CustomerOrderLine, CustomerRow } from '../api/customers';
import { getApiErrorMessage } from '../api/errorMessage';
import type {
  FulfillmentType,
  OrderCommercialStatus,
  OrderStatus,
  Publication,
} from '../api/orders';
import { DrawerTitle, PageHeader, StatusPill } from '../components/UiPrimitives';
import { orderCommercialStatusMeta, orderStatusMeta } from '../utils/displayDictionary';
import { shippingChannelLabel } from './orderDeliveryDisplay';
import {
  commercialStatusLabel,
  formatCoverage,
  fulfillmentTypeLabel,
  publicationLabel,
  statusLabel,
} from './orderUtils';

const { Text } = Typography;
const PAGE_SIZE = 20;

function PublicationTags({ pubs }: { pubs: string[] }) {
  return (
    <Space size={4} wrap>
      {pubs.map((p) => (
        <Tag key={p}>{publicationLabel(p as Publication)}</Tag>
      ))}
    </Space>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const { message } = App.useApp();

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      void message.success(`已复制${label}`);
    } catch {
      void message.error(`无法复制${label}，请手动选择复制`);
    }
  }

  return (
    <Button
      type="text"
      size="small"
      icon={<CopyOutlined />}
      aria-label={`复制${label}`}
      title={`复制${label}`}
      onClick={() => void copy()}
    />
  );
}

function summarizeAddresses(lines: readonly CustomerOrderLine[], listedAddress: string | null | undefined) {
  const counts = new Map<string, number>();
  let addressedLines = 0;
  for (const line of lines) {
    const address = line.recipient_address.trim();
    if (!address) continue;
    counts.set(address, (counts.get(address) ?? 0) + 1);
    addressedLines += 1;
  }

  // 详情查询不受列表搜索词限制。优先采用详情中最常用的地址，同频时保留列表代表地址。
  let primary = listedAddress?.trim() ?? '';
  let highestCount = counts.get(primary) ?? 0;
  for (const [address, count] of counts) {
    if (count > highestCount) {
      primary = address;
      highestCount = count;
    }
  }

  return { primary, count: counts.size, allShared: counts.size === 1 && addressedLines === lines.length };
}

function CustomerOrderCard({ line, alternateAddress, onClose }: {
  line: CustomerOrderLine;
  alternateAddress: string;
  onClose: () => void;
}) {
  const orderStatus = line.order_status as OrderStatus;
  const commercialStatus = line.commercial_status as OrderCommercialStatus | null;
  const coverage = line.issue_label || (line.issue_number != null
    ? `第 ${line.issue_number} 期`
    : formatCoverage(line.coverage_start_date, line.coverage_end_date));

  return (
    <li className="app-drawer-order-card">
      <div className="app-drawer-order-row">
        <div className="app-drawer-order-meta">
          <Link className="app-drawer-order-code" to={`/orders/${line.order_id}`} onClick={onClose}>
            {line.order_code || `#${line.order_id}`}
          </Link>
          <time className="app-drawer-card-secondary" dateTime={line.order_date}>{line.order_date}</time>
        </div>
        <div className="app-drawer-order-status">
          <StatusPill tone={orderStatusMeta[orderStatus]?.tone} dot={false}>{statusLabel(orderStatus)}</StatusPill>
          {commercialStatus && (
            <StatusPill tone={orderCommercialStatusMeta[commercialStatus]?.tone} dot={false}>
              {commercialStatusLabel(commercialStatus)}
            </StatusPill>
          )}
        </div>
      </div>
      <div className="app-drawer-order-row">
        <div className="app-drawer-order-meta">
          <strong>{publicationLabel(line.publication as Publication)}</strong>
          {coverage !== '-' && <Tag>{coverage}</Tag>}
          <span className="app-drawer-card-secondary">{fulfillmentTypeLabel(line.fulfillment_type as FulfillmentType)}</span>
          <span className="app-drawer-card-secondary">{shippingChannelLabel(line.shipping_channel)}</span>
        </div>
        <strong className="app-drawer-order-quantity">{line.quantity} 份</strong>
      </div>
      {alternateAddress && (
        <div className="app-drawer-address-line app-drawer-order-address">
          <Tag color="orange">异地地址</Tag>
          <span className="app-drawer-address-value">{alternateAddress}</span>
          <CopyButton value={alternateAddress} label="异地地址" />
        </div>
      )}
    </li>
  );
}

export default function CustomerList() {
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Pick<CustomerRow, 'recipient_name' | 'recipient_phone'> | null>(null);

  const params = { search: search || undefined, page, page_size: PAGE_SIZE };
  const listQuery = useQuery({
    queryKey: customerQueryKeys.list(params),
    queryFn: () => listCustomers(params).then((r) => r.data),
  });

  const detailQuery = useQuery({
    queryKey: customerQueryKeys.detail(
      selected?.recipient_name ?? '',
      selected?.recipient_phone,
    ),
    queryFn: () =>
      getCustomerDetail(
        selected!.recipient_name,
        selected!.recipient_phone,
      ).then((r) => r.data),
    enabled: selected !== null,
  });

  const detail = detailQuery.isSuccess ? detailQuery.data : undefined;
  const currentRow = selected && listQuery.isSuccess ? listQuery.data.rows.find((row) =>
    row.recipient_name === selected.recipient_name && row.recipient_phone === selected.recipient_phone
  ) : undefined;
  const listedAddress = detail?.lines.length === 0 ? null : currentRow?.primary_address;
  const addresses = useMemo(() => summarizeAddresses(detail?.lines ?? [], listedAddress), [detail, listedAddress]);
  const hasMultipleAddresses = addresses.count > 1;
  const publications = detail?.publications ?? currentRow?.publications ?? [];
  const phone = selected?.recipient_phone?.trim();
  const closeDrawer = () => setSelected(null);

  const columns: TableColumnsType<CustomerRow> = [
    {
      title: '收报人',
      dataIndex: 'recipient_name',
      key: 'recipient_name',
      render: (v) => <Text strong>{v}</Text>,
    },
    {
      title: '电话',
      dataIndex: 'recipient_phone',
      key: 'recipient_phone',
      render: (v) => v || <Text type="secondary">—</Text>,
    },
    {
      title: '代表地址',
      dataIndex: 'primary_address',
      key: 'primary_address',
      render: (v, r) => (
        <Space size={4} wrap>
          <Text>{v || '—'}</Text>
          {r.address_count > 1 && (
            <Tag color="orange">{r.address_count} 个地址</Tag>
          )}
        </Space>
      ),
    },
    {
      title: '在订份数',
      dataIndex: 'total_quantity',
      key: 'total_quantity',
      align: 'right',
      sorter: (a, b) => a.total_quantity - b.total_quantity,
      render: (v) => <Text strong>{v}</Text>,
    },
    {
      title: '订单数',
      dataIndex: 'order_count',
      key: 'order_count',
      align: 'right',
      sorter: (a, b) => a.order_count - b.order_count,
    },
    {
      title: '涉及刊物',
      dataIndex: 'publications',
      key: 'publications',
      render: (v: string[]) => <PublicationTags pubs={v} />,
    },
    {
      title: '最近下单',
      dataIndex: 'last_order_date',
      key: 'last_order_date',
      render: (v) => v ?? <Text type="secondary">—</Text>,
    },
  ];

  return (
    <div>
      <PageHeader
        title="客户管理"
        description="当前客户指收报人：按收件人姓名和电话归并，统计当前在订份数、刊物与关联订单。"
      />

      <Card size="small" style={{ marginBottom: 16 }}>
        <Input.Search
          placeholder="搜索 收报人 / 电话 / 地址"
          allowClear
          style={{ maxWidth: 360 }}
          onSearch={(v) => {
            setSearch(v);
            setPage(1);
          }}
        />
      </Card>

      {listQuery.isError ? (
        <Alert
          type="error"
          showIcon
          title="收报人列表加载失败"
          description={getApiErrorMessage(listQuery.error, '未能取得收报人列表')}
          action={<Button size="small" loading={listQuery.isFetching} onClick={() => void listQuery.refetch()}>重试</Button>}
        />
      ) : (
        <Table<CustomerRow>
          rowKey={(r) => `${r.recipient_name}|${r.recipient_phone ?? ''}`}
          size="small"
          loading={listQuery.isLoading}
          columns={columns}
          dataSource={listQuery.data?.rows ?? []}
          onRow={({ recipient_name, recipient_phone }) => ({
            onClick: () => setSelected({ recipient_name, recipient_phone }),
            style: { cursor: 'pointer' },
          })}
          pagination={{
            current: page,
            pageSize: PAGE_SIZE,
            total: listQuery.data?.total ?? 0,
            onChange: setPage,
            showTotal: (t) => `共 ${t} 位收报人`,
          }}
          locale={{ emptyText: '暂无收报人（生效订单录入履约目标后自动出现）' }}
        />
      )}

      <Drawer
        size={820}
        open={selected !== null}
        onClose={closeDrawer}
        rootClassName="app-drawer-root customer-detail-drawer"
        title={
          <DrawerTitle
            icon={<UserOutlined />}
            title={selected?.recipient_name ?? '收报人详情'}
            description={phone ? <><span>{phone}</span><CopyButton value={phone} label="联系电话" /></> : '未记录联系电话'}
            status={detail?.lines.length ? <StatusPill tone="success">在订收报人</StatusPill> : null}
          />
        }
        footer={(
          <div className="app-drawer-footer">
            <span className="app-drawer-footer-tip"><b aria-hidden="true">✓</b>订单明细按当前有效履约目标汇总</span>
            <Button onClick={closeDrawer}>返回列表</Button>
          </div>
        )}
      >
        {selected && (
          <div className="app-drawer-stack">
            <section className="app-drawer-summary-card" aria-label="收报人摘要">
              <dl className="app-drawer-summary-metrics">
                <div>
                  <dt>在订份数</dt>
                  <dd><strong>{detail?.total_quantity ?? currentRow?.total_quantity ?? '—'}</strong> 份</dd>
                </div>
                <div>
                  <dt>关联订单</dt>
                  <dd><strong>{detail?.order_count ?? currentRow?.order_count ?? '—'}</strong> 笔</dd>
                </div>
                <div>
                  <dt>涉及刊物</dt>
                  <dd>{publications.length ? <PublicationTags pubs={publications} /> : '—'}</dd>
                </div>
              </dl>
              <div className="app-drawer-address-line app-drawer-summary-address">
                <div className="app-drawer-address-label">
                  <strong>常用收件地址</strong>
                  {hasMultipleAddresses && <Tag color="orange">共 {addresses.count} 个地址</Tag>}
                </div>
                <span className="app-drawer-address-value">{addresses.primary || '未记录收件地址'}</span>
                {addresses.primary && <CopyButton value={addresses.primary} label="常用收件地址" />}
              </div>
            </section>

            <section aria-labelledby="customer-order-heading">
              <div className="app-drawer-order-heading">
                <h2 id="customer-order-heading">履约订单明细</h2>
                {detail && <Tag>{detail.lines.length} 条</Tag>}
                {(hasMultipleAddresses || addresses.allShared) && (
                  <span className="app-drawer-order-hint app-drawer-card-secondary">
                    {hasMultipleAddresses ? '异地地址已在对应订单卡片中标出' : '全部订单使用同一收件地址，已合并展示于上方'}
                  </span>
                )}
              </div>
              {detailQuery.isError ? (
                <Alert
                  type="error"
                  showIcon
                  title="加载履约订单明细失败"
                  description={getApiErrorMessage(detailQuery.error, '未能取得收报人履约订单明细')}
                  action={<Button size="small" loading={detailQuery.isFetching} onClick={() => void detailQuery.refetch()}>重试</Button>}
                />
              ) : !detail ? (
                <div className="app-drawer-order-loading" role="status" aria-label="正在加载履约订单明细"><Spin /></div>
              ) : detail.lines.length === 0 ? (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无在订履约明细" />
              ) : (
                <ul className="app-drawer-order-list" role="list">
                  {detail.lines.map((line) => {
                    const address = line.recipient_address.trim();
                    return (
                      <CustomerOrderCard
                        key={line.target_id}
                        line={line}
                        alternateAddress={hasMultipleAddresses && address !== addresses.primary ? address : ''}
                        onClose={closeDrawer}
                      />
                    );
                  })}
                </ul>
              )}
            </section>
          </div>
        )}
      </Drawer>
    </div>
  );
}
