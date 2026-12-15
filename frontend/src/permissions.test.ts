import { describe, expect, it } from 'vitest';
import { capabilitiesForRole } from './permissions';

describe('role capabilities', () => {
  it('keeps viewer accounts strictly read-only', () => {
    expect(capabilitiesForRole('viewer')).toEqual({
      isAdmin: false,
      isViewer: true,
      canMutate: false,
      canEditOrders: false,
      canExportSensitive: false,
      canDownload: true,
    });
  });

  it('restricts operators to order entry, editing, import and confirmation', () => {
    expect(capabilitiesForRole('operator')).toMatchObject({
      isAdmin: false,
      isViewer: false,
      canMutate: false,
      canEditOrders: true,
      canExportSensitive: false,
      canDownload: true,
    });
  });

  it('allows administrators to manage all modules and export originals', () => {
    expect(capabilitiesForRole('admin')).toMatchObject({
      isAdmin: true,
      canMutate: true,
      canEditOrders: true,
      canExportSensitive: true,
    });
  });

  it('fails closed for unknown or missing roles', () => {
    expect(capabilitiesForRole('unexpected').canMutate).toBe(false);
    expect(capabilitiesForRole(undefined).canEditOrders).toBe(false);
    expect(capabilitiesForRole(null).canExportSensitive).toBe(false);
    expect(capabilitiesForRole(null).canDownload).toBe(false);
  });
});
