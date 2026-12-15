import api from './client';

export type EntityCode = 'press' | 'media';
export type EntityFilter = EntityCode | 'pending';

export interface FinancialEntity {
  code: EntityCode;
  name: string;
  version: number;
  tax_no: string | null;
  registered_address: string | null;
  phone: string | null;
  bank_name: string | null;
  bank_account: string | null;
}

export const entityQueryKey = ['financial-entities'] as const;
export const getFinancialEntities = () => api.get<FinancialEntity[]>('/finance/entities');
export const updateFinancialEntity = (code: EntityCode, body: Omit<FinancialEntity, 'name' | 'code'>) =>
  api.put<FinancialEntity>(`/finance/entities/${code}`, body);
