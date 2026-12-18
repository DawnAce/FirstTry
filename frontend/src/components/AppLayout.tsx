import { Layout, Menu, Badge, Avatar, Dropdown, Tooltip, Alert } from 'antd';
import {
  UserOutlined,
  BellOutlined,
  QuestionCircleOutlined,
  LogoutOutlined,
} from '@ant-design/icons';
import { Outlet, useNavigate, useLocation } from 'react-router-dom';
import { useAuth } from '../contexts/AuthContext';
import GlobalSearch from './GlobalSearch';
import { useTaskSummary } from './useTaskSummary';
import {
  courierFunctions,
  findBusinessCenter,
  findBusinessModule,
  findCourierFunction,
  findPostalFunction,
  postalFunctions,
} from '../businessPortalConfig';
import type { MenuProps } from 'antd';

const { Sider, Content, Header } = Layout;

export default function AppLayout() {
  const navigate = useNavigate();
  const location = useLocation();
  const { user, logout } = useAuth();
  const pathname = location.pathname;
  const center = findBusinessCenter(pathname);
  const module = findBusinessModule(center, pathname);
  const postalFunction = findPostalFunction(pathname);
  const courierFunction = findCourierFunction(pathname, location.search);
  const isBusinessHome = pathname === '/';
  const isTasks = pathname === '/tasks';
  const tasks = useTaskSummary();
  const count = tasks.failure ? '!' : tasks.count;
  const isCenterPortal = center?.path === pathname;

  const menuItems: MenuProps['items'] = isBusinessHome
    ? [{ key: '/', icon: <span className="business-nav-emoji">🏠</span>, label: '业务首页' }]
    : center?.modules.map((item) => {
        const children = item.key === 'postal'
          ? postalFunctions
          : item.key === 'courier'
            ? courierFunctions
            : undefined;
        return children
          ? {
              key: `${item.key}-navigation`,
              icon: <span className="business-nav-emoji">{item.icon}</span>,
              label: item.title,
              children: children.map((child) => ({
                key: child.path,
                icon: <span className="business-nav-emoji">{child.icon}</span>,
                label: child.title,
              })),
            }
          : { key: item.path, icon: <span className="business-nav-emoji">{item.icon}</span>, label: item.title };
      }) ?? [];

  menuItems.splice(isBusinessHome ? 1 : 0, 0, {
    key: '/tasks',
    icon: <span className="business-nav-emoji">📋</span>,
    label: <>我的待办 <Badge count={count} /></>,
  });
  const selectedKeys = isBusinessHome || isTasks
    ? [pathname]
    : postalFunction
      ? [postalFunction.path]
      : courierFunction
        ? [courierFunction.path]
        : !isCenterPortal && module ? [module.path] : [];

  const breadcrumbs: Array<{ label: string; path?: string }> = [{ label: '业务首页', path: isBusinessHome ? undefined : '/' }];
  if (center) breadcrumbs.push({ label: center.title, path: isCenterPortal ? undefined : center.path });
  if (isTasks) breadcrumbs.push({ label: '我的待办' });
  if (module && !isCenterPortal) {
    breadcrumbs.push({ label: module.title });
    const currentFunction = postalFunction ?? courierFunction;
    if (currentFunction) breadcrumbs.push({ label: currentFunction.title });
  }

  const userMenuItems: MenuProps['items'] = [{ key: 'logout', icon: <LogoutOutlined />, label: '退出登录', onClick: logout }];

  return (
    <Layout className={isTasks ? 'task-layout' : undefined} style={{ minHeight: '100vh' }}>
      <Sider width={252} className="app-sider">
        <div className="app-sider-inner">
          <button className="app-sider-logo" onClick={() => navigate('/')} aria-label="返回业务首页">
            <span className="app-sider-logo-icon">发</span>
            <span className="app-sider-logo-text">
              <span className="app-sider-logo-title">发行系统</span>
              <span className="app-sider-logo-subtitle">中国经营报</span>
            </span>
          </button>

          <div className="app-sider-menu">
            {!isBusinessHome && (
              <button className="business-nav-back" onClick={() => navigate('/')}>
                ← 返回业务首页
              </button>
            )}
            {center && <div className="business-nav-caption">{center.title}</div>}
            <Menu
              key={center?.key ?? 'business-home'}
              mode="inline"
              defaultOpenKeys={center?.key === 'fulfilment' ? ['postal-navigation', 'courier-navigation'] : []}
              selectedKeys={selectedKeys}
              onClick={({ key }) => { if (key.startsWith('/')) navigate(key); }}
              items={menuItems}
            />
            <div className="business-nav-note">
              {isTasks ? '业务提醒随办理进度更新。' : isBusinessHome
                ? '具体业务菜单已收进各业务中心，首页不再平铺全部功能。'
                : center?.key === 'fulfilment'
                  ? '邮局管理与快递管理均可直接展开；上传运单不会覆盖发货计划。'
                  : `当前只显示“${center?.title}”下的功能，减少无关菜单干扰。`}
            </div>
          </div>

          <div className="app-sider-footer">
            <Dropdown menu={{ items: userMenuItems }} placement="topRight" trigger={['click']}>
              <div className="app-sider-user">
                <Avatar size={38} icon={<UserOutlined />} style={{ background: 'var(--color-accent)', flexShrink: 0 }} />
                <div className="app-sider-user-info">
                  <span className="app-sider-user-name">{user?.username}</span>
                  <span className="app-sider-user-role">
                    {user?.role === 'admin' ? '管理员' : user?.role === 'operator' ? '订单操作员' : '演示访客 · 只读'}
                  </span>
                </div>
              </div>
            </Dropdown>
          </div>
        </div>
      </Sider>

      <Layout>
        <Header className="app-header">
          <nav className="app-breadcrumb" aria-label="面包屑">
            {breadcrumbs.map((item, index) => (
              <span key={`${item.label}-${index}`}>
                {index > 0 && <i>/</i>}
                {item.path ? <button onClick={() => navigate(item.path!)}>{item.label}</button> : <b>{item.label}</b>}
              </span>
            ))}
          </nav>
          <div className="app-header-right">
            <GlobalSearch />
            <Tooltip title="帮助"><button className="app-header-icon-btn" aria-label="帮助"><QuestionCircleOutlined /></button></Tooltip>
            <Tooltip title={tasks.failure ? '待办读取失败，进入待办页重试' : '我的待办'}>
              <Badge count={tasks.failure ? '!' : tasks.bellCount}><button className="app-header-icon-btn" aria-label="我的待办" onClick={() => navigate('/tasks')}><BellOutlined /></button></Badge>
            </Tooltip>
          </div>
        </Header>
        {user?.role === 'viewer' && (
          <Alert
            banner
            showIcon
            type="info"
            message="演示只读模式，可浏览业务记录。含收件信息的文件由管理员导出。"
          />
        )}
        <Content className="app-content"><Outlet context={tasks} /></Content>
      </Layout>
    </Layout>
  );
}
