export type AppRole = 'admin' | 'operator' | 'viewer';

export interface RoleCapabilities {
  isAdmin: boolean;
  isViewer: boolean;
  /** 通用写权限。操作员的订单录入能力单独判断。 */
  canMutate: boolean;
  canEditOrders: boolean;
  canExportSensitive: boolean;
  canDownload: boolean;
}

export function capabilitiesForRole(role: string | null | undefined): RoleCapabilities {
  const isAdmin = role === 'admin';
  const isViewer = role === 'viewer';
  const canEditOrders = isAdmin || role === 'operator';
  return {
    isAdmin,
    isViewer,
    canMutate: isAdmin,
    canEditOrders,
    canExportSensitive: isAdmin,
    canDownload: canEditOrders || isViewer,
  };
}
