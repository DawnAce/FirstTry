import api from './client';
import { appQueryKeys } from './invalidation';

export type Warehouse = 'office' | 'zto';
export type MovementKind = 'opening' | 'receipt' | 'revise_receipt' | 'withdrawal' | 'loss' | 'stocktake';

export const warehouseLabels: Record<Warehouse, string> = {
  office: '报社库房',
  zto: '中通库房',
};

export interface WarehouseBalance {
  warehouse: Warehouse;
  version: number;
  opening: number | null;
  received: number;
  transferred: number;
  makeup: number;
  issued: number;
  lost: number;
  adjustment: number;
  stocktaken: boolean;
  balance: number;
}

export interface InventoryMovement {
  warehouse: Warehouse;
  version: number;
  balance_before: number;
  kind: MovementKind;
  quantity: number;
  reason: string;
  correction_of?: number;
  reference?: string | null;
  destination?: string | null;
}

export interface InventoryEntry {
  id: number;
  warehouse: Warehouse;
  kind: MovementKind | 'transfer' | 'makeup';
  delta: number;
  quantity: number;
  reason: string;
  correction_of: number | null;
  reference: string | null;
  destination: string | null;
  user_name: string | null;
  shipping_detail_id: number | null;
  created_at: string | null;
}

export interface InventoryLedger {
  issue_number: number;
  balances: WarehouseBalance[];
  entries: InventoryEntry[];
}

export const inventoryQueryKey = (issueId: number) => [...appQueryKeys.circulation(issueId), 'inventory'] as const;
export const getIssueInventory = (issueId: number) => api.get<InventoryLedger>(`/issues/${issueId}/inventory`);
export const recordInventoryMovement = (issueId: number, body: InventoryMovement) =>
  api.post<{ id: number }>(`/issues/${issueId}/inventory`, body);
